"""Full-data backup v3 for the local Hapa Language foundation.

The existing :mod:`hapa_language.backup` v2 format remains the small
application-ledger backup.  This module owns a separate, closed full-data
format for the corpus, immutable artifact vault, acquisition receipts,
catalogs, optional projection receipts, and encrypted private annotations.

No caller-supplied arbitrary tree is accepted.  Every source has a fixed
scope, every copied file is single-link regular custody, and the published
bundle is an exact manifest closure.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import fcntl
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .backup import (
    BACKUP_FORMAT,
    BackupError,
    BackupManager,
    _card_plane_audit,
    _database_audit,
)
from .capacity_reservations import (
    CapacityReservationCoordinator,
    CapacityReservationError,
    _default_capacity_probe as _shared_capacity_probe,
    _reserve_guard,
    capacity_control_root as canonical_capacity_control_root,
    validate_reservation_receipt_binding,
)
from .constants import asset_root
from .corpus import CORPUS_APPLICATION_ID, CORPUS_DATABASE_NAME, CORPUS_SCHEMA_VERSION, CorpusStore
from .evidence_catalog import catalog_digest, validate_evidence_source_catalog
from .events import canonical_json, utc_now
from .opportunity_evidence import (
    INDEX_APPLICATION_ID,
    INDEX_SCHEMA_ID,
    INDEX_SCHEMA_VERSION,
    _INDEX_SCHEMA,
    validate_alignment_edge_record,
    validate_lexical_sense_record,
    validate_usage_evidence_record,
)
from .storage import (
    COMMON_SCHEMA,
    DATABASE_FILENAMES,
    PARTITIONS,
    PRIVATE_SCHEMA,
    PUBLIC_SCHEMA,
)
from .wikidict_current_refresh import (
    ACQUISITION_RECEIPT_SCHEMA,
    AcquisitionSpec,
    CurrentRefreshError,
    ResumableArtifactVault,
)
from .corpus_query import CorpusQueryCore, CorpusQueryError, LegacySnapshotIndex


FULL_DATA_BACKUP_FORMAT = "hapa.language.full-data-backup.v3"
RESTORE_DEBT_SCHEMA_V1 = "hapa.language.full-data-restore-debt.v1"
RESTORE_DEBT_SCHEMA_V2 = "hapa.language.full-data-restore-debt.v2"
RESTORE_DEBT_SCHEMA_V3 = "hapa.language.full-data-restore-debt.v3"
RESTORE_DEBT_SCHEMA = RESTORE_DEBT_SCHEMA_V3
RESTORE_CONTROL_RECORD_SCHEMA = "hapa.language.full-data-restore-control-record.v1"
EMBEDDED_CAPACITY_AUTHORITY_SCOPE = (
    "embedded_receipt_self_consistency_only_not_live_ledger_or_operation_authority"
)
FULL_DATA_MANIFEST = "manifest.json"
FULL_DATA_MANIFEST_DIGEST = "manifest.sha256"
MEMBERS_DIRECTORY = "members"
DEFAULT_RESERVE_BYTES = 64 * 1024 * 1024 * 1024
ABSOLUTE_MAX_LOGICAL_BYTES = 256 * 1024 * 1024 * 1024
DEFAULT_MAX_LOGICAL_BYTES = ABSOLUTE_MAX_LOGICAL_BYTES
CLONE_METADATA_HEADROOM_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_SECRET_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "authorization",
        "bearer_token",
        "bootstrap_secret",
        "cookie",
        "credential",
        "credentials",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "session",
        "session_id",
        "token",
    }
)
_RECEIPT_SCOPES = ("slice", "current", "diff", "query")
_APPLICATION_MEMBER_SCOPES: Mapping[str, str] = {
    "database/private.sqlite3": "private_event_ledger_sqlite_backup_image",
    "database/public.sqlite3": "public_event_ledger_sqlite_backup_image",
    "card-plane/outbox.sqlite3": "card_plane_sqlite_backup_image",
}
_OPPORTUNITY_INDEX_PATH = "data-foundation/opportunity-evidence.sqlite"
_OPPORTUNITY_INDEX_SCOPE = "opportunity_evidence_sqlite_backup_image"
_DATA_FOUNDATION_JOB_PREFIX = "data-foundation/jobs/"
_DATA_FOUNDATION_JOB_SCOPE = "data_foundation_job_receipt"
_DATA_FOUNDATION_JOB_SCHEMA = "hapa.language.data-foundation-job.v1"
_CURRENT_REGISTRATION_SCHEMA = "hapa.language.wikidict-snapshot-registration.v1"
_CURRENT_REFRESH_AUDIT_SCHEMA = "hapa.language.current-refresh-backup-closure.v1"
_CURRENT_REFRESH_PREFIX = "wikidict-current-refresh/"
_CURRENT_REFRESH_SCOPES = frozenset(
    {
        "current_refresh_acquisition_receipt",
        "current_refresh_artifact_object",
        "current_refresh_snapshot_database",
        "current_refresh_snapshot_receipt",
    }
)
_LEGACY_QUERY_AUDIT_SCHEMA = "hapa.language.legacy-query-backup-closure.v1"
_LEGACY_QUERY_SCOPES = frozenset(
    {"legacy_query_snapshot_database", "legacy_query_snapshot_receipt"}
)
_CORPUS_PLANES: Mapping[str, Tuple[str, ...]] = {
    "snapshot": ("datasets", "dataset_files"),
    "import": ("import_runs", "import_authorities", "file_imports", "source_rows"),
    "qa": (
        "wikidict_qa_runs",
        "wikidict_namespace_quarantines",
        "wikidict_anomaly_facts",
        "wikidict_reciprocal_disagreements",
    ),
    "coverage": ("coverage_projections", "coverage_pairs"),
    "search": ("titles", "title_aliases", "title_observations", "directed_edges", "rejects"),
    "opportunity": ("opportunities",),
    "decision": (
        "opportunity_scores",
        "opportunity_triage_inputs",
        "opportunity_current",
        "projection_metadata",
    ),
}


class FullDataBackupError(RuntimeError):
    """A stable, fail-closed full-data backup error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        capacity_receipt: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.capacity_receipt = (
            None if capacity_receipt is None else dict(capacity_receipt)
        )


def _failure_code(error: BaseException) -> str:
    value = getattr(error, "code", None)
    return str(value) if isinstance(value, str) and value else type(error).__name__


def _translate_capacity_error(
    error: CapacityReservationError,
    *,
    code: Optional[str] = None,
    message: Optional[str] = None,
) -> FullDataBackupError:
    translated = FullDataBackupError(
        error.code if code is None else code,
        error.message if message is None else message,
    )
    original_code = getattr(error, "original_error_code", None)
    if isinstance(original_code, str) and original_code:
        translated.original_error_code = original_code  # type: ignore[attr-defined]
    cleanup = getattr(error, "cleanup_evidence", None)
    if isinstance(cleanup, Mapping):
        translated.cleanup_evidence = dict(cleanup)  # type: ignore[attr-defined]
    return translated


def _raise_cleanup_failure(
    code: str,
    message: str,
    original: BaseException,
    cleanup: BaseException,
) -> None:
    error = FullDataBackupError(
        code,
        "%s; original_error=%s; cleanup_error=%s"
        % (message, _failure_code(original), _failure_code(cleanup)),
    )
    error.original_error_code = _failure_code(original)  # type: ignore[attr-defined]
    error.cleanup_error_code = _failure_code(cleanup)  # type: ignore[attr-defined]
    original_evidence = getattr(original, "cleanup_evidence", None)
    cleanup_evidence = getattr(cleanup, "cleanup_evidence", None)
    retained_evidence: Dict[str, Any] = {}
    if isinstance(cleanup_evidence, Mapping):
        retained_evidence.update(dict(cleanup_evidence))
    elif isinstance(original_evidence, Mapping):
        retained_evidence.update(dict(original_evidence))
    retained_evidence.setdefault("status", "failed")
    retained_evidence.setdefault("automatic_cleanup", False)
    original_move = getattr(original, "move_evidence", None)
    if isinstance(original_move, Mapping):
        retained_evidence["original_move_transition"] = dict(original_move)
    cleanup_move = getattr(cleanup, "move_evidence", None)
    if isinstance(cleanup_move, Mapping):
        retained_evidence["cleanup_move_transition"] = dict(cleanup_move)
        error.move_evidence = dict(cleanup_move)  # type: ignore[attr-defined]
        error.move_completed = True  # type: ignore[attr-defined]
        error.move_destination_bound = (  # type: ignore[attr-defined]
            cleanup_move.get("destination_identity_bound") is True
        )
    elif isinstance(original_move, Mapping):
        error.move_evidence = dict(original_move)  # type: ignore[attr-defined]
        error.move_completed = True  # type: ignore[attr-defined]
        error.move_destination_bound = (  # type: ignore[attr-defined]
            original_move.get("destination_identity_bound") is True
        )
    retained_evidence["cleanup_failure"] = {
        "code": _failure_code(cleanup),
        "original_error_code": _failure_code(original),
    }
    if (
        isinstance(original_evidence, Mapping)
        and dict(original_evidence) != retained_evidence
    ):
        retained_evidence["original_cleanup_evidence"] = dict(
            original_evidence
        )
    error.cleanup_evidence = retained_evidence  # type: ignore[attr-defined]
    raise error from original


def _path_identity(path: Path, *, kind: str) -> Tuple[int, int]:
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise FullDataBackupError(
            "publication_ownership_missing",
            "%s path is unavailable" % kind,
        ) from exc
    expected_mode = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
    if stat.S_ISLNK(details.st_mode) or not expected_mode(details.st_mode):
        raise FullDataBackupError(
            "publication_ownership_unsafe",
            "%s path is not a real owned object" % kind,
        )
    return (int(details.st_dev), int(details.st_ino))


def _require_path_identity(
    path: Path,
    expected: Tuple[int, int],
    *,
    kind: str,
    code: str,
) -> None:
    if _path_identity(path, kind=kind) != expected:
        raise FullDataBackupError(
            code,
            "%s path identity differs from this operation" % kind,
        )


def _darwin_renameatx_noreplace(
    from_fd: int,
    from_name: bytes,
    to_fd: int,
    to_name: bytes,
) -> None:
    """Rename one directory name without replacing an occupied destination."""

    if sys.platform != "darwin":
        raise FullDataBackupError(
            "restore_atomic_noreplace_unavailable",
            "atomic no-replace restore moves are unavailable on this platform",
        )
    try:
        renameatx_np = ctypes.CDLL(None, use_errno=True).renameatx_np
    except (AttributeError, OSError) as exc:
        raise FullDataBackupError(
            "restore_atomic_noreplace_unavailable",
            "the platform atomic no-replace rename primitive is unavailable",
        ) from exc
    renameatx_np.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameatx_np.restype = ctypes.c_int
    ctypes.set_errno(0)
    # Darwin's RENAME_EXCL guarantees that an occupied destination name is
    # left untouched.  It is deliberately not emulated with a pathname check.
    result = renameatx_np(from_fd, from_name, to_fd, to_name, 0x00000004)
    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number))


def _rename_directory_noreplace(
    source: Path,
    destination: Path,
    *,
    expected_identity: Tuple[int, int],
    conflict_code: str,
    failure_code: str,
) -> None:
    """Atomically move an identity-bound sibling directory, never replacing."""

    source = Path(source)
    destination = Path(destination)
    if (
        source.parent != destination.parent
        or source == destination
        or source.name in {"", ".", ".."}
        or destination.name in {"", ".", ".."}
        or Path(source.name).name != source.name
        or Path(destination.name).name != destination.name
    ):
        raise FullDataBackupError(
            "restore_atomic_noreplace_invalid",
            "atomic restore moves require distinct closed sibling names",
        )
    if sys.platform != "darwin":
        raise FullDataBackupError(
            "restore_atomic_noreplace_unavailable",
            "atomic no-replace restore moves are unavailable on this platform",
        )

    parent_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    parent_fd = -1
    try:
        parent_fd = os.open(str(source.parent), parent_flags)
        parent_details = os.fstat(parent_fd)
        if not stat.S_ISDIR(parent_details.st_mode):
            raise FullDataBackupError(
                failure_code,
                "restore move parent is not a real directory",
            )
        source_name = os.fsencode(source.name)
        destination_name = os.fsencode(destination.name)
        try:
            source_details = os.stat(
                source_name,
                dir_fd=parent_fd,
                follow_symlinks=False,
            )
        except OSError as exc:
            raise FullDataBackupError(
                failure_code,
                "restore move source is unavailable",
            ) from exc
        if (
            stat.S_ISLNK(source_details.st_mode)
            or not stat.S_ISDIR(source_details.st_mode)
            or (int(source_details.st_dev), int(source_details.st_ino))
            != expected_identity
        ):
            raise FullDataBackupError(
                failure_code,
                "restore move source identity differs from this operation",
            )
        try:
            _darwin_renameatx_noreplace(
                parent_fd,
                source_name,
                parent_fd,
                destination_name,
            )
        except OSError as exc:
            if exc.errno in {errno.EEXIST, errno.ENOTEMPTY}:
                raise FullDataBackupError(
                    conflict_code,
                    "restore move destination appeared before publication",
                ) from exc
            unsupported = {
                value
                for value in (
                    getattr(errno, "ENOTSUP", None),
                    getattr(errno, "EOPNOTSUPP", None),
                    errno.EINVAL,
                )
                if value is not None
            }
            if exc.errno in unsupported:
                raise FullDataBackupError(
                    "restore_atomic_noreplace_unsupported_filesystem",
                    "the destination filesystem does not support atomic no-replace moves",
                ) from exc
            if exc.errno == errno.ENOSYS:
                raise FullDataBackupError(
                    "restore_atomic_noreplace_unavailable",
                    "the platform atomic no-replace rename primitive is unavailable",
                ) from exc
            if exc.errno == errno.EXDEV:
                raise FullDataBackupError(
                    "restore_atomic_noreplace_cross_device",
                    "an atomic restore move cannot cross devices",
                ) from exc
            raise FullDataBackupError(
                failure_code,
                "atomic restore move failed",
            ) from exc
        try:
            try:
                destination_details = os.stat(
                    destination_name,
                    dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            except OSError as exc:
                raise FullDataBackupError(
                    failure_code,
                    "restore move destination is unavailable after publication",
                ) from exc
            if (
                stat.S_ISLNK(destination_details.st_mode)
                or not stat.S_ISDIR(destination_details.st_mode)
                or (int(destination_details.st_dev), int(destination_details.st_ino))
                != expected_identity
            ):
                raise FullDataBackupError(
                    failure_code,
                    "restore move destination identity differs from this operation",
                )
            os.fsync(parent_fd)
        except BaseException as post_move_failure:
            def observed_identity(name: bytes) -> Optional[Tuple[int, int]]:
                try:
                    observed = os.stat(
                        name,
                        dir_fd=parent_fd,
                        follow_symlinks=False,
                    )
                except OSError:
                    return None
                if stat.S_ISLNK(observed.st_mode) or not stat.S_ISDIR(
                    observed.st_mode
                ):
                    return None
                return (int(observed.st_dev), int(observed.st_ino))

            source_observed = observed_identity(source_name)
            destination_observed = observed_identity(destination_name)
            destination_bound = destination_observed == expected_identity
            if isinstance(post_move_failure, FullDataBackupError):
                move_error = post_move_failure
            else:
                move_error = FullDataBackupError(
                    failure_code,
                    "atomic restore move completed but its durable boundary failed",
                )
            move_error.move_completed = True  # type: ignore[attr-defined]
            move_error.move_destination_bound = destination_bound  # type: ignore[attr-defined]
            move_error.move_evidence = {  # type: ignore[attr-defined]
                "status": "move_completed_durability_or_identity_uncertain",
                "source_path": (
                    str(source)
                    if source_observed == expected_identity
                    else None
                ),
                "source_canonical_path": str(source),
                "source_observed_identity": (
                    None if source_observed is None else list(source_observed)
                ),
                "destination_path": (
                    str(destination) if destination_bound else None
                ),
                "destination_canonical_path": str(destination),
                "destination_observed_identity": (
                    None
                    if destination_observed is None
                    else list(destination_observed)
                ),
                "expected_identity": list(expected_identity),
                "destination_identity_bound": destination_bound,
                "parent_durability_confirmed": False,
                "automatic_cleanup": False,
                "retry_permitted": False,
                "retry_mode": "manual_reconciliation_required",
            }
            if move_error is post_move_failure:
                raise move_error
            raise move_error from post_move_failure
    except FullDataBackupError:
        raise
    except OSError as exc:
        raise FullDataBackupError(
            failure_code,
            "atomic restore move could not establish its durable parent boundary",
        ) from exc
    finally:
        if parent_fd >= 0:
            os.close(parent_fd)


def _strict_remove_tree(
    path: Path,
    *,
    original: Optional[BaseException] = None,
    code: str = "backup_cleanup_failed",
    expected_identity: Optional[Tuple[int, int]] = None,
) -> None:
    try:
        details = path.lstat()
    except FileNotFoundError:
        return
    try:
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise FullDataBackupError(
                "cleanup_refused", "managed cleanup target is not a real directory"
            )
        if expected_identity is not None and (
            int(details.st_dev), int(details.st_ino)
        ) != expected_identity:
            raise FullDataBackupError(
                "cleanup_identity_drift",
                "managed cleanup target identity differs from this operation",
            )
        shutil.rmtree(str(path))
        if path.exists() or path.is_symlink():
            raise FullDataBackupError(
                "cleanup_incomplete", "managed cleanup target remains"
            )
    except BaseException as cleanup:
        if original is not None:
            _raise_cleanup_failure(code, "managed cleanup failed", original, cleanup)
        if isinstance(cleanup, FullDataBackupError):
            raise
        raise FullDataBackupError(code, "managed cleanup failed") from cleanup


def _retained_tree_storage_receipt(
    path: Path,
    *,
    expected_identity: Tuple[int, int],
) -> Dict[str, Any]:
    """Measure an identity-bound tree without following or removing names."""

    try:
        root = path.lstat()
    except FileNotFoundError as exc:
        raise FullDataBackupError(
            "restore_cleanup_debt_identity_drift",
            "retained restore tree is no longer available at its bound name",
        ) from exc
    except OSError as exc:
        raise FullDataBackupError(
            "restore_retained_tree_measurement_failed",
            "retained restore tree could not be inspected exactly",
        ) from exc
    if (
        stat.S_ISLNK(root.st_mode)
        or not stat.S_ISDIR(root.st_mode)
        or (int(root.st_dev), int(root.st_ino)) != expected_identity
    ):
        raise FullDataBackupError(
            "restore_cleanup_debt_identity_drift",
            "retained restore tree identity differs from its durable marker",
        )
    root_device = int(root.st_dev)
    apparent_bytes = int(root.st_size)
    allocated_bytes = _allocated_bytes(root)
    entry_count = 1

    def signature(details: os.stat_result) -> Tuple[int, ...]:
        return (
            int(details.st_dev),
            int(details.st_ino),
            int(details.st_mode),
            int(details.st_nlink),
            int(details.st_size),
            int(getattr(details, "st_blocks", -1)),
            int(getattr(details, "st_mtime_ns", int(details.st_mtime * 1e9))),
            int(getattr(details, "st_ctime_ns", int(details.st_ctime * 1e9))),
        )

    def visit(
        directory: Path,
        expected_directory_identity: Tuple[int, int],
    ) -> None:
        nonlocal apparent_bytes, allocated_bytes, entry_count
        try:
            before = os.lstat(directory)
            if (
                stat.S_ISLNK(before.st_mode)
                or not stat.S_ISDIR(before.st_mode)
                or (int(before.st_dev), int(before.st_ino))
                != expected_directory_identity
            ):
                raise FullDataBackupError(
                    "restore_retained_tree_measurement_drift",
                    "retained restore directory changed during measurement",
                )
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise FullDataBackupError(
                "restore_retained_tree_measurement_failed",
                "retained restore tree could not be measured exactly",
            ) from exc
        observed: List[Tuple[str, Tuple[int, ...]]] = []
        for entry in entries:
            try:
                details = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise FullDataBackupError(
                    "restore_retained_tree_measurement_failed",
                    "retained restore entry changed during measurement",
                ) from exc
            if int(details.st_dev) != root_device:
                raise FullDataBackupError(
                    "restore_retained_tree_cross_device",
                    "retained restore tree crosses a device boundary",
                )
            entry_count += 1
            apparent_bytes += int(details.st_size)
            allocated_bytes += _allocated_bytes(details)
            observed.append((entry.name, signature(details)))
            if stat.S_ISDIR(details.st_mode) and not stat.S_ISLNK(details.st_mode):
                visit(
                    Path(entry.path),
                    (int(details.st_dev), int(details.st_ino)),
                )

        try:
            after = os.lstat(directory)
            after_entries = sorted(
                os.scandir(directory), key=lambda item: item.name
            )
            after_observed = [
                (
                    entry.name,
                    signature(entry.stat(follow_symlinks=False)),
                )
                for entry in after_entries
            ]
        except OSError as exc:
            raise FullDataBackupError(
                "restore_retained_tree_measurement_failed",
                "retained restore tree changed during final measurement",
            ) from exc
        if signature(after) != signature(before) or after_observed != observed:
            raise FullDataBackupError(
                "restore_retained_tree_measurement_drift",
                "retained restore tree changed during measurement",
            )

    visit(path, expected_identity)
    _require_path_identity(
        path,
        expected_identity,
        kind="directory",
        code="restore_cleanup_debt_identity_drift",
    )
    return {
        "path": str(path),
        "device": expected_identity[0],
        "inode": expected_identity[1],
        "entry_count": entry_count,
        "apparent_bytes": apparent_bytes,
        "allocated_bytes": allocated_bytes,
        "measurement": "lstat_recursive_no_symlink_follow_stable_recheck",
        "automatic_deletion": False,
        "manual_operator_action_required": True,
        "capacity_accounting": (
            "preexisting_target_bytes_were_present_in_admission_measurement;"
            "new_restore_closure_was_the_reserved_increment;retention_adds_no_"
            "unreserved_peak"
        ),
    }


def _retained_tree_identity_receipt(
    path: Path,
    *,
    expected_identity: Tuple[int, int],
    role: str,
) -> Dict[str, Any]:
    """Bind a retained restore tree without deleting its canonical name."""

    _require_path_identity(
        path,
        expected_identity,
        kind="directory",
        code="restore_retained_tree_identity_drift",
    )
    storage = _retained_tree_storage_receipt(
        path, expected_identity=expected_identity
    )
    receipt = {
        "role": role,
        "name": path.name,
        "identity": list(expected_identity),
        "entry_count": storage["entry_count"],
        "apparent_bytes": storage["apparent_bytes"],
        "allocated_bytes": storage["allocated_bytes"],
        "measurement": storage["measurement"],
        "automatic_deletion": False,
        "manual_operator_action_required": True,
    }
    _require_path_identity(
        path,
        expected_identity,
        kind="directory",
        code="restore_retained_tree_identity_drift",
    )
    return receipt


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise FullDataBackupError("duplicate_json_key", "JSON contains a duplicate key")
        result[key] = value
    return result


def _reject_nonfinite(_value: str) -> None:
    raise FullDataBackupError("nonfinite_json_number", "JSON contains a non-finite number")


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def _sha256_json(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _allocated_bytes(details: os.stat_result) -> int:
    blocks = getattr(details, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        return blocks * 512
    return int(details.st_size)


def _open_regular(path: Path) -> Tuple[int, os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise FullDataBackupError("unsafe_file", "a managed file is unsafe or unavailable") from exc
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        os.close(descriptor)
        raise FullDataBackupError(
            "unsafe_file", "managed files must be single-link regular custody"
        )
    if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
        os.close(descriptor)
        raise FullDataBackupError("foreign_file_owner", "a managed file has a foreign owner")
    return descriptor, details


def _hash_descriptor(
    descriptor: int, *, progress: Optional[Callable[[], None]] = None
) -> Tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    if progress is not None:
        progress()
    while True:
        chunk = os.read(descriptor, CHUNK_BYTES)
        if not chunk:
            return digest.hexdigest(), length
        digest.update(chunk)
        length += len(chunk)
        if progress is not None:
            progress()


def _hash_file(
    path: Path, *, progress: Optional[Callable[[], None]] = None
) -> Tuple[str, int, int]:
    descriptor, details = _open_regular(path)
    try:
        digest, length = _hash_descriptor(descriptor, progress=progress)
    finally:
        os.close(descriptor)
    if length != details.st_size:
        raise FullDataBackupError("file_changed", "a managed file changed while it was read")
    return digest, length, _allocated_bytes(details)


def _real_directory(path: Path, *, create: bool = False) -> os.stat_result:
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise FullDataBackupError("missing_directory", "a required directory is unavailable") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise FullDataBackupError("unsafe_directory", "managed directories must be real directories")
    if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
        raise FullDataBackupError("foreign_directory_owner", "a managed directory has a foreign owner")
    return details


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise FullDataBackupError("unsafe_directory", "fsync target is not a directory")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _safe_logical_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise FullDataBackupError("unsafe_member_path", "backup member path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise FullDataBackupError("unsafe_member_path", "backup member path is not normalized")
    encoded = value.encode("utf-8")
    if len(encoded) > 4096 or any(byte < 0x20 or byte == 0x7F for byte in encoded):
        raise FullDataBackupError("unsafe_member_path", "backup member path is outside its bounds")
    return value


def _safe_name(value: str, field: str) -> str:
    if not isinstance(value, str) or _SAFE_ID_RE.fullmatch(value) is None:
        raise FullDataBackupError("invalid_identifier", "%s is invalid" % field)
    return value


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _walk_regular(root: Path) -> List[Path]:
    root_details = _real_directory(root)
    root_device = root_details.st_dev
    result: List[Path] = []

    def visit(directory: Path) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise FullDataBackupError("unreadable_directory", "a managed directory is unreadable") from exc
        for entry in entries:
            path = Path(entry.path)
            try:
                details = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise FullDataBackupError("unsafe_file", "a managed entry is unavailable") from exc
            if details.st_dev != root_device:
                raise FullDataBackupError("mounted_path_rejected", "managed trees cannot cross devices")
            if stat.S_ISLNK(details.st_mode):
                raise FullDataBackupError("symlink_rejected", "managed trees cannot contain symbolic links")
            if stat.S_ISDIR(details.st_mode):
                visit(path)
            elif stat.S_ISREG(details.st_mode) and details.st_nlink == 1:
                if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
                    raise FullDataBackupError("foreign_file_owner", "a managed file has a foreign owner")
                result.append(path)
            elif stat.S_ISREG(details.st_mode):
                raise FullDataBackupError("hardlink_rejected", "managed trees cannot contain hard links")
            else:
                raise FullDataBackupError("special_file_rejected", "managed trees cannot contain special files")

    visit(root)
    return result


def _read_json(path: Path) -> Dict[str, Any]:
    descriptor, _details = _open_regular(path)
    raw = bytearray()
    try:
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > 32 * 1024 * 1024:
                raise FullDataBackupError("json_too_large", "managed JSON exceeds its byte ceiling")
    finally:
        os.close(descriptor)
    try:
        value = json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise FullDataBackupError("invalid_json", "managed JSON is invalid") from exc
    if not isinstance(value, dict):
        raise FullDataBackupError("invalid_json", "managed JSON must be an object")
    return value


def _decode_json_object(raw: bytes, *, code: str, message: str) -> Dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise FullDataBackupError(code, message) from exc
    if not isinstance(value, dict):
        raise FullDataBackupError(code, message)
    return value


def _control_record(
    value: Mapping[str, Any],
    *,
    sequence: int,
    previous_record_sha256: Optional[str],
) -> Dict[str, Any]:
    basis = {
        "schema": RESTORE_CONTROL_RECORD_SCHEMA,
        "sequence": sequence,
        "previous_record_sha256": previous_record_sha256,
        "value": dict(value),
    }
    return {**basis, "record_sha256": _sha256_json(basis)}


def _read_control_records(raw: bytes) -> List[Dict[str, Any]]:
    if not raw or not raw.endswith(b"\n"):
        raise FullDataBackupError(
            "operation_marker_incomplete",
            "operation marker journal has an incomplete durable record",
        )
    records: List[Dict[str, Any]] = []
    previous_digest: Optional[str] = None
    for sequence, line in enumerate(raw.splitlines(keepends=True), start=1):
        value = _decode_json_object(
            line,
            code="operation_marker_invalid",
            message="operation marker journal is invalid",
        )
        required = {
            "schema",
            "sequence",
            "previous_record_sha256",
            "value",
            "record_sha256",
        }
        basis = {key: item for key, item in value.items() if key != "record_sha256"}
        if (
            set(value) != required
            or value.get("schema") != RESTORE_CONTROL_RECORD_SCHEMA
            or value.get("sequence") != sequence
            or value.get("previous_record_sha256") != previous_digest
            or not isinstance(value.get("value"), dict)
            or value.get("record_sha256") != _sha256_json(basis)
            or line != _json_bytes(value)
        ):
            raise FullDataBackupError(
                "operation_marker_invalid",
                "operation marker journal chain does not verify",
            )
        records.append(value)
        previous_digest = str(value["record_sha256"])
    return records


def _read_json_control(path: Path) -> Tuple[Dict[str, Any], Tuple[int, int]]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise FullDataBackupError(
            "operation_marker_read_failed",
            "operation marker could not be opened for exact reading",
        ) from exc
    identity: Optional[Tuple[int, int]] = None
    locked = False

    def marker_read_failure(cause: OSError) -> FullDataBackupError:
        failure = FullDataBackupError(
            "operation_marker_read_failed",
            "operation marker could not be read exactly",
        )
        if identity is not None:
            failure.marker_identity = identity  # type: ignore[attr-defined]
        return failure

    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        locked = True
        details = os.fstat(descriptor)
        identity = (int(details.st_dev), int(details.st_ino))
        if (
            not stat.S_ISREG(details.st_mode)
            or stat.S_IMODE(details.st_mode) != 0o600
            or details.st_nlink != 1
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        ):
            raise FullDataBackupError(
                "operation_marker_unsafe",
                "operation marker must be owner-private single-link custody",
            )
        _require_path_identity(
            path,
            identity,
            kind="file",
            code="operation_marker_identity_drift",
        )
        raw = bytearray()
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > 1024 * 1024:
                raise FullDataBackupError(
                    "operation_marker_oversize",
                    "operation marker exceeds its byte ceiling",
                )
        records = _read_control_records(bytes(raw))
        _require_path_identity(
            path,
            identity,
            kind="file",
            code="operation_marker_identity_drift",
        )
        return dict(records[-1]["value"]), identity
    except FullDataBackupError as exc:
        if identity is not None:
            exc.marker_identity = identity  # type: ignore[attr-defined]
        raise
    except OSError as exc:
        raise marker_read_failure(exc) from exc
    finally:
        cleanup_error: Optional[OSError] = None
        try:
            if locked:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError as exc:
            cleanup_error = exc
        try:
            os.close(descriptor)
        except OSError as exc:
            if cleanup_error is None:
                cleanup_error = exc
        if cleanup_error is not None and sys.exc_info()[0] is None:
            raise marker_read_failure(cleanup_error) from cleanup_error


def _write_json_control(
    path: Path,
    value: Mapping[str, Any],
    *,
    replace_identity: Optional[Tuple[int, int]] = None,
) -> Tuple[int, int]:
    """Create or append to one owner-private operation journal.

    Creation is atomic no-replace.  State advancement writes through an open
    descriptor for the identity already owned by the operation.  A concurrent
    replacement of the canonical name is therefore never overwritten; the
    owned descriptor receives the append and final identity validation reports
    retry-required custody drift.
    """

    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    if replace_identity is None:
        flags |= os.O_CREAT | os.O_EXCL
    descriptor = -1
    try:
        descriptor = os.open(str(path), flags, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or stat.S_IMODE(details.st_mode) != 0o600
            or details.st_nlink != 1
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        ):
            raise FullDataBackupError(
                "operation_marker_unsafe", "operation marker stage is unsafe"
            )
        identity = (int(details.st_dev), int(details.st_ino))
        if replace_identity is not None and identity != replace_identity:
            raise FullDataBackupError(
                "operation_marker_identity_drift",
                "operation marker identity differs from this operation",
            )
        _require_path_identity(
            path,
            identity,
            kind="file",
            code="operation_marker_identity_drift",
        )
        os.lseek(descriptor, 0, os.SEEK_SET)
        prior = bytearray()
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            prior.extend(chunk)
            if len(prior) > 1024 * 1024:
                raise FullDataBackupError(
                    "operation_marker_oversize",
                    "operation marker exceeds its byte ceiling",
                )
        records = [] if not prior else _read_control_records(bytes(prior))
        previous = None if not records else str(records[-1]["record_sha256"])
        record = _control_record(
            value,
            sequence=len(records) + 1,
            previous_record_sha256=previous,
        )
        raw = _json_bytes(record)
        if len(prior) + len(raw) > 1024 * 1024:
            raise FullDataBackupError(
                "operation_marker_oversize", "operation marker exceeds its byte ceiling"
            )
        os.lseek(descriptor, 0, os.SEEK_END)
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise FullDataBackupError(
                    "operation_marker_write_failed",
                    "operation marker write stalled",
                )
            view = view[written:]
        os.fsync(descriptor)
        _require_path_identity(
            path,
            identity,
            kind="file",
            code="operation_marker_identity_drift",
        )
        _fsync_directory(path.parent)
        return identity
    except BaseException:
        # A partial or name-detached operation journal is retained as custody
        # evidence.  Conditional unlink after a separate identity check would
        # be able to delete an unrelated same-user replacement.
        raise
    finally:
        if descriptor >= 0:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


def _assert_no_secret_fields(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in _SECRET_KEYS:
                raise FullDataBackupError(
                    "secret_field_rejected", "a structured backup source contains a prohibited secret field"
                )
            _assert_no_secret_fields(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_secret_fields(item)


def _artifact_references(value: Any, *, snapshot_inventory: bool = False) -> Dict[str, set]:
    """Return only explicit content-address fields from a structured receipt.

    Generic ``sha256`` values are not artifact references except inside the
    acquisition snapshot inventory, where that field is the closed contract.
    This prevents unrelated digests from widening backup authority.
    """

    result: Dict[str, set] = {"raw": set(), "derived": set()}

    def visit(item: Any, in_inventory: bool = False) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                if key == "artifact_sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["raw"].add(child)
                elif key == "derived_artifact_sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["derived"].add(child)
                elif key == "inventory" and isinstance(child, list):
                    for row in child:
                        visit(row, True)
                elif in_inventory and key == "sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["raw"].add(child)
                else:
                    visit(child, in_inventory)
        elif isinstance(item, list):
            for child in item:
                visit(child, in_inventory)

    visit(value, snapshot_inventory)
    return result


def _merge_artifact_references(target: Dict[str, set], value: Mapping[str, set]) -> None:
    for artifact_class in ("raw", "derived"):
        target[artifact_class].update(value.get(artifact_class, set()))


def _validate_current_registration(value: Mapping[str, Any]) -> Dict[str, Any]:
    receipt = dict(value)
    expected_fields = {
        "schema",
        "snapshot_id",
        "snapshot_kind",
        "provider_locator",
        "provider_receipt_sha256",
        "provider_content_sha256",
        "row_count",
        "coverage_sha256",
        "registered_at",
        "immutable",
        "production_current_claimed",
        "receipt_sha256",
    }
    locator = receipt.get("provider_locator")
    if (
        set(receipt) != expected_fields
        or receipt.get("schema") != _CURRENT_REGISTRATION_SCHEMA
        or receipt.get("snapshot_kind") != "current_staged"
        or receipt.get("immutable") is not True
        or receipt.get("production_current_claimed") is not False
        or not isinstance(receipt.get("snapshot_id"), str)
        or not receipt["snapshot_id"]
        or not isinstance(locator, Mapping)
        or set(locator) != {"kind", "path"}
        or locator.get("kind") != "state_relative"
        or not isinstance(locator.get("path"), str)
        or not isinstance(receipt.get("row_count"), int)
        or isinstance(receipt.get("row_count"), bool)
        or receipt["row_count"] < 0
        or any(
            not isinstance(receipt.get(field), str)
            or _DIGEST_RE.fullmatch(str(receipt[field])) is None
            for field in (
                "provider_receipt_sha256",
                "provider_content_sha256",
                "coverage_sha256",
                "receipt_sha256",
            )
        )
        or receipt.get("receipt_sha256")
        != _sha256_json(
            {key: item for key, item in receipt.items() if key != "receipt_sha256"}
        )
    ):
        raise FullDataBackupError(
            "current_registration_invalid",
            "a current snapshot registration is invalid or is not restorable state-relative custody",
        )
    return receipt


def _current_registrations(root: Path) -> List[Dict[str, Any]]:
    if not root.exists() and not root.is_symlink():
        return []
    registrations: List[Dict[str, Any]] = []
    seen = set()
    for path in _walk_regular(root):
        if path.suffix.lower() != ".json":
            continue
        value = _read_json(path)
        if value.get("schema") != _CURRENT_REGISTRATION_SCHEMA:
            continue
        if value.get("snapshot_kind") != "current_staged":
            continue
        receipt = _validate_current_registration(value)
        snapshot_id = receipt["snapshot_id"]
        expected_name = "snapshot-%s.json" % _sha256_json(snapshot_id)
        if path.parent != root or path.name != expected_name:
            raise FullDataBackupError(
                "current_registration_path_invalid",
                "a current registration is not stored at its canonical mirror path",
            )
        if snapshot_id in seen:
            raise FullDataBackupError(
                "current_registration_duplicate",
                "a current snapshot has more than one registration receipt",
            )
        seen.add(snapshot_id)
        registrations.append(receipt)
    return sorted(registrations, key=lambda item: item["snapshot_id"])


def _current_provider_relative(registration: Mapping[str, Any]) -> str:
    relative = _safe_logical_path(str(registration["provider_locator"]["path"]))
    parts = PurePosixPath(relative).parts
    if (
        len(parts) != 5
        or parts[:3] != ("wikidict-current-refresh", "snapshots", "sha256")
        or _DIGEST_RE.fullmatch(parts[4]) is None
        or parts[3] != parts[4][:2]
    ):
        raise FullDataBackupError(
            "current_provider_path_invalid",
            "a registered current provider is outside the immutable snapshot address space",
        )
    return relative


def _readonly_current_vault(root: Path) -> ResumableArtifactVault:
    """Construct a verifier-only vault view without creating managed paths."""

    vault = object.__new__(ResumableArtifactVault)
    vault.chunk_bytes = CHUNK_BYTES
    vault.state_root = root.parent
    vault.root = root
    vault.partials = root / "partials"
    vault.objects = root / "objects" / "sha256"
    vault.receipts = root / "receipts"
    vault.quarantine = root / "quarantine"
    vault.locks = root / "locks"
    return vault


def _current_receipt_candidates(
    vault: ResumableArtifactVault,
) -> Dict[str, Tuple[Path, AcquisitionSpec, Dict[str, Any]]]:
    root = vault.receipts
    if not root.exists() and not root.is_symlink():
        return {}
    result: Dict[str, Tuple[Path, AcquisitionSpec, Dict[str, Any]]] = {}
    for path in _walk_regular(root):
        if path.parent != root or path.suffix.lower() != ".json":
            raise FullDataBackupError(
                "current_receipt_path_invalid",
                "current acquisition receipts must be direct JSON members",
            )
        value = _read_json(path)
        if value.get("schema") != ACQUISITION_RECEIPT_SCHEMA:
            raise FullDataBackupError(
                "current_receipt_schema_invalid",
                "the current acquisition receipt directory contains an unsupported record",
            )
        spec_value = value.get("spec")
        if not isinstance(spec_value, Mapping):
            raise FullDataBackupError(
                "current_receipt_invalid", "a current acquisition receipt lacks its closed spec"
            )
        try:
            spec = AcquisitionSpec(**dict(spec_value))
            spec.validate()
        except (TypeError, CurrentRefreshError) as exc:
            raise FullDataBackupError(
                "current_receipt_invalid", "a current acquisition receipt spec is invalid"
            ) from exc
        if vault.receipt_path(spec) != path:
            raise FullDataBackupError(
                "current_receipt_path_invalid",
                "a current acquisition receipt is not stored at its spec address",
            )
        digest = value.get("receipt_digest")
        if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
            raise FullDataBackupError(
                "current_receipt_invalid", "a current acquisition receipt digest is invalid"
            )
        if digest in result:
            raise FullDataBackupError(
                "current_receipt_duplicate", "current acquisition receipt identity is duplicated"
            )
        result[digest] = (path, spec, value)
    return result


def _verify_current_binding(
    binding: Mapping[str, Any],
    receipt: Mapping[str, Any],
    spec: AcquisitionSpec,
    *,
    dumpstatus: bool,
) -> None:
    common = (
        spec.language == binding.get("language")
        and spec.snapshot_date == binding.get("snapshot_date")
        and spec.source_url == binding.get("source_url")
        and spec.expected_bytes == binding.get("bytes")
        and receipt.get("local_sha256") == binding.get("local_sha256")
        and receipt.get("receipt_digest") == binding.get("receipt_digest")
    )
    if dumpstatus:
        valid = (
            common
            and spec.table == "dumpstatus"
            and spec.expected_sha1 is None
            and spec.expected_sha256 == binding.get("pinned_source_sha256")
        )
    else:
        valid = (
            common
            and spec.table == binding.get("table")
            and spec.expected_sha1 == binding.get("official_sha1")
            and spec.expected_sha256
            in {None, binding.get("local_sha256")}
        )
    if not valid:
        raise FullDataBackupError(
            "current_binding_invalid",
            "a current snapshot binding does not match its verified acquisition receipt",
        )


def _current_query_oracle(provider: Any) -> Dict[str, Any]:
    pairs: Dict[str, Any] = {}
    for source, target in (("vi", "ko"), ("ko", "vi")):
        key = source + ">" + target
        rows = provider.connection.execute(
            "SELECT qid,source_title,target_title,relation FROM topic_edges "
            "WHERE source_language=? AND target_language=? ORDER BY qid LIMIT 1",
            (source, target),
        ).fetchall()
        sample = [
            {
                "qid": str(row["qid"]),
                "source_title_sha256": hashlib.sha256(
                    bytes(row["source_title"])
                ).hexdigest(),
                "target_title_sha256": hashlib.sha256(
                    bytes(row["target_title"])
                ).hexdigest(),
                "relation": row["relation"],
            }
            for row in rows
        ]
        total = int(provider.receipt["directed_pair_counts"][key])
        if len(sample) != min(total, 1):
            raise FullDataBackupError(
                "current_query_oracle_failed",
                "a restored Vietnamese/Korean query disagrees with the sealed pair count",
            )
        basis = {
            "direction": key,
            "total_rows": total,
            "sample": sample,
            "network_required": False,
            "lexical_equivalence_claimed": False,
        }
        pairs[key] = {**basis, "result_sha256": _sha256_json(basis)}
    return pairs


def _registered_current_closure(
    state_root: Path, registration: Mapping[str, Any]
) -> Dict[str, Any]:
    from .corpus_query import CorpusQueryError, CurrentSnapshotIndex

    relative = _current_provider_relative(registration)
    provider_path = state_root / PurePosixPath(relative)
    if not _inside(provider_path, state_root):
        raise FullDataBackupError(
            "current_provider_path_invalid", "a current provider escapes the selected state root"
        )
    try:
        index = CurrentSnapshotIndex(provider_path)
    except (CorpusQueryError, CurrentRefreshError, OSError) as exc:
        raise FullDataBackupError(
            "current_provider_invalid", "a registered current provider does not deeply verify"
        ) from exc
    try:
        coverage = index.coverage()
        snapshot_receipt = dict(index.receipt)
        if (
            index.snapshot_id != registration["snapshot_id"]
            or snapshot_receipt.get("receipt_digest")
            != registration["provider_receipt_sha256"]
            or snapshot_receipt.get("semantic_digest")
            != registration["provider_content_sha256"]
            or snapshot_receipt.get("counts", {}).get("directed_topic_edges")
            != registration["row_count"]
            or _sha256_json(coverage) != registration["coverage_sha256"]
        ):
            raise FullDataBackupError(
                "current_registration_provider_mismatch",
                "a current registration does not bind its provider",
            )
        oracle = _current_query_oracle(index)
    except FullDataBackupError:
        raise
    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
        raise FullDataBackupError(
            "current_query_oracle_failed",
            "a registered current snapshot cannot satisfy the offline query oracle",
        ) from exc
    finally:
        index.close()

    vault_root = state_root / "wikidict-current-refresh"
    if vault_root.is_symlink() or not vault_root.is_dir():
        raise FullDataBackupError(
            "current_vault_missing", "registered current custody has no real artifact vault"
        )
    vault = _readonly_current_vault(vault_root)
    _real_directory(vault.objects)
    candidates = _current_receipt_candidates(vault)
    sources: Dict[str, Dict[str, Any]] = {}

    def add_source(path: Path, logical: str, scope: str, role: str) -> None:
        logical = _safe_logical_path(logical)
        prior = sources.get(logical)
        row = {"source_path": path, "path": logical, "scope": scope, "role": role}
        if prior is not None and prior != row:
            raise FullDataBackupError(
                "current_member_conflict", "current refresh closure selects conflicting members"
            )
        sources[logical] = row

    add_source(
        provider_path / "receipt.json",
        relative + "/receipt.json",
        "current_refresh_snapshot_receipt",
        "snapshot_receipt",
    )
    add_source(
        provider_path / "graph.sqlite3",
        relative + "/graph.sqlite3",
        "current_refresh_snapshot_database",
        "snapshot_database",
    )
    acquisition_rows: List[Dict[str, Any]] = []
    binding_sets = (
        (snapshot_receipt.get("artifact_bindings", []), False),
        (snapshot_receipt.get("dumpstatus_bindings", []), True),
    )
    for bindings, dumpstatus in binding_sets:
        for binding in bindings:
            digest = binding.get("receipt_digest") if isinstance(binding, Mapping) else None
            candidate = candidates.get(str(digest))
            if candidate is None:
                raise FullDataBackupError(
                    "current_receipt_missing",
                    "a registered current snapshot acquisition receipt is missing",
                )
            receipt_path, spec, raw_receipt = candidate
            try:
                verified = vault.verified_receipt(spec)
            except (CurrentRefreshError, OSError) as exc:
                raise FullDataBackupError(
                    "current_receipt_invalid",
                    "a registered current acquisition receipt or object does not verify",
                ) from exc
            if verified is None or verified != raw_receipt:
                raise FullDataBackupError(
                    "current_receipt_invalid",
                    "a registered current acquisition receipt changed during verification",
                )
            _verify_current_binding(binding, verified, spec, dumpstatus=dumpstatus)
            object_path = vault.object_path(str(verified["local_sha256"]))
            _real_directory(object_path.parent)
            receipt_logical = (
                "wikidict-current-refresh/receipts/" + receipt_path.name
            )
            object_logical = (
                "wikidict-current-refresh/objects/sha256/%s/%s"
                % (verified["local_sha256"][:2], verified["local_sha256"])
            )
            role = (
                "dumpstatus:%s" % spec.language
                if dumpstatus
                else "artifact:%s:%s" % (spec.language, spec.table)
            )
            add_source(
                receipt_path,
                receipt_logical,
                "current_refresh_acquisition_receipt",
                role + ":receipt",
            )
            add_source(
                object_path,
                object_logical,
                "current_refresh_artifact_object",
                role + ":object",
            )
            acquisition_rows.append(
                {
                    "role": role,
                    "receipt_digest": verified["receipt_digest"],
                    "local_sha256": verified["local_sha256"],
                    "receipt_path": receipt_logical,
                    "object_path": object_logical,
                }
            )
    return {
        "snapshot_id": registration["snapshot_id"],
        "semantic_digest": snapshot_receipt["semantic_digest"],
        "synthetic_fixture": snapshot_receipt["synthetic_fixture"],
        "artifact_record_count": snapshot_receipt["artifact_record_count"],
        "dumpstatus_record_count": snapshot_receipt["dumpstatus_record_count"],
        "provider_path": relative,
        "registration_receipt_sha256": registration["receipt_sha256"],
        "acquisition": sorted(acquisition_rows, key=lambda item: item["role"]),
        "acquisition_manifest_sha256": _sha256_json(
            sorted(acquisition_rows, key=lambda item: item["role"])
        ),
        "vi_ko_query_oracle": oracle,
        "sources": [sources[key] for key in sorted(sources)],
    }


def _current_refresh_audit(
    state_root: Path, members: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    registrations = _current_registrations(state_root / "receipts" / "diff")
    current_members = {
        str(member["path"]): member
        for member in members
        if member.get("scope") in _CURRENT_REFRESH_SCOPES
    }
    if not registrations:
        if current_members:
            raise FullDataBackupError(
                "current_members_unregistered",
                "current refresh members have no registered snapshot authority",
            )
        basis = {
            "schema": _CURRENT_REFRESH_AUDIT_SCHEMA,
            "status": "not_present",
            "registered_snapshot_count": 0,
            "production_snapshot_count": 0,
            "synthetic_snapshot_count": 0,
            "acquisition_receipt_count": 0,
            "object_count": 0,
            "snapshots": [],
        }
        return {**basis, "closure_sha256": _sha256_json(basis)}

    expected_paths: Dict[str, Dict[str, Any]] = {}
    snapshots: List[Dict[str, Any]] = []
    for registration in registrations:
        closure = _registered_current_closure(state_root, registration)
        provider_members: List[Dict[str, Any]] = []
        for source in closure.pop("sources"):
            logical = source["path"]
            member = current_members.get(logical)
            if member is None or member.get("scope") != source["scope"]:
                raise FullDataBackupError(
                    "current_member_missing",
                    "a registered current snapshot member is absent from the full-data cut",
                )
            expected_paths[logical] = source
            provider_members.append(
                {
                    "path": logical,
                    "scope": source["scope"],
                    "role": source["role"],
                    "sha256": member["sha256"],
                    "byte_length": member["byte_length"],
                }
            )
        snapshots.append(
            {
                **closure,
                "provider_members": sorted(
                    provider_members, key=lambda item: (item["role"], item["path"])
                ),
            }
        )
    if set(current_members) != set(expected_paths):
        raise FullDataBackupError(
            "current_member_closure_inexact",
            "the full-data cut has missing or unrelated current refresh members",
        )
    snapshots.sort(key=lambda item: item["snapshot_id"])
    unique_receipts = {
        member["path"]
        for snapshot in snapshots
        for member in snapshot["provider_members"]
        if member["scope"] == "current_refresh_acquisition_receipt"
    }
    unique_objects = {
        member["path"]
        for snapshot in snapshots
        for member in snapshot["provider_members"]
        if member["scope"] == "current_refresh_artifact_object"
    }
    basis = {
        "schema": _CURRENT_REFRESH_AUDIT_SCHEMA,
        "status": "included",
        "registered_snapshot_count": len(snapshots),
        "production_snapshot_count": sum(
            item["synthetic_fixture"] is False for item in snapshots
        ),
        "synthetic_snapshot_count": sum(
            item["synthetic_fixture"] is True for item in snapshots
        ),
        "acquisition_receipt_count": len(unique_receipts),
        "object_count": len(unique_objects),
        "snapshots": snapshots,
    }
    return {**basis, "closure_sha256": _sha256_json(basis)}


def _validate_legacy_query_registration(value: Mapping[str, Any]) -> Dict[str, Any]:
    receipt = dict(value)
    fields = {
        "schema",
        "snapshot_id",
        "snapshot_kind",
        "provider_locator",
        "provider_receipt_sha256",
        "provider_content_sha256",
        "row_count",
        "coverage_sha256",
        "registered_at",
        "immutable",
        "production_current_claimed",
        "receipt_sha256",
    }
    locator = receipt.get("provider_locator")
    if (
        set(receipt) != fields
        or receipt.get("schema") != _CURRENT_REGISTRATION_SCHEMA
        or receipt.get("snapshot_kind") != "legacy_slice"
        or receipt.get("immutable") is not True
        or receipt.get("production_current_claimed") is not False
        or not isinstance(receipt.get("snapshot_id"), str)
        or not receipt["snapshot_id"]
        or not isinstance(locator, Mapping)
        or set(locator) != {"kind", "path"}
        or locator.get("kind") != "state_relative"
        or not isinstance(locator.get("path"), str)
        or not isinstance(receipt.get("row_count"), int)
        or isinstance(receipt.get("row_count"), bool)
        or receipt["row_count"] < 0
        or any(
            not isinstance(receipt.get(field), str)
            or _DIGEST_RE.fullmatch(str(receipt[field])) is None
            for field in (
                "provider_receipt_sha256",
                "provider_content_sha256",
                "coverage_sha256",
                "receipt_sha256",
            )
        )
        or receipt.get("receipt_sha256")
        != _sha256_json(
            {key: item for key, item in receipt.items() if key != "receipt_sha256"}
        )
    ):
        raise FullDataBackupError(
            "legacy_query_registration_invalid",
            "legacy query registration is invalid or not restorable state-relative custody",
        )
    return receipt


def _legacy_query_registrations(root: Path) -> List[Dict[str, Any]]:
    if not root.exists() and not root.is_symlink():
        return []
    result: List[Dict[str, Any]] = []
    seen = set()
    for path in _walk_regular(root):
        if path.suffix.lower() != ".json":
            continue
        value = _read_json(path)
        if (
            value.get("schema") != _CURRENT_REGISTRATION_SCHEMA
            or value.get("snapshot_kind") != "legacy_slice"
        ):
            continue
        receipt = _validate_legacy_query_registration(value)
        snapshot_id = receipt["snapshot_id"]
        if path.parent != root or path.name != "snapshot-%s.json" % _sha256_json(snapshot_id):
            raise FullDataBackupError(
                "legacy_query_registration_path_invalid",
                "legacy query registration is not stored at its canonical mirror path",
            )
        if snapshot_id in seen:
            raise FullDataBackupError(
                "legacy_query_registration_duplicate",
                "legacy query snapshot has more than one registration receipt",
            )
        seen.add(snapshot_id)
        result.append(receipt)
    return sorted(result, key=lambda item: item["snapshot_id"])


def _legacy_query_provider_relative(registration: Mapping[str, Any]) -> str:
    relative = _safe_logical_path(str(registration["provider_locator"]["path"]))
    parts = PurePosixPath(relative).parts
    v1 = (
        len(parts) == 5
        and parts[:3] == ("wikidict-query-core", "indexes", "sha256")
        and _DIGEST_RE.fullmatch(parts[4]) is not None
        and parts[3] == parts[4][:2]
    )
    v2 = (
        len(parts) == 11
        and parts[:5]
        == ("wikidict-query-core", "indexes", "v2", "profiles", "sha256")
        and _DIGEST_RE.fullmatch(parts[6]) is not None
        and parts[5] == parts[6][:2]
        and parts[7:9] == ("snapshots", "sha256")
        and _DIGEST_RE.fullmatch(parts[10]) is not None
        and parts[9] == parts[10][:2]
    )
    low_peak = (
        len(parts) == 12
        and parts[:6]
        == (
            "wikidict-query-core",
            "indexes",
            "low-peak",
            "v1",
            "strategies",
            "sha256",
        )
        and _DIGEST_RE.fullmatch(parts[7]) is not None
        and parts[6] == parts[7][:2]
        and parts[8:10] == ("snapshots", "sha256")
        and _DIGEST_RE.fullmatch(parts[11]) is not None
        and parts[10] == parts[11][:2]
    )
    if not (v1 or v2 or low_peak):
        raise FullDataBackupError(
            "legacy_query_provider_path_invalid",
            "registered legacy provider is outside the immutable query address space",
        )
    return relative


def _legacy_query_oracle(provider: LegacySnapshotIndex) -> Dict[str, Any]:
    core = CorpusQueryCore(provider)
    snapshot_id = provider.snapshot_id
    try:
        first = core.scan(snapshot_id, limit=3)
        second = (
            core.scan(snapshot_id, limit=3, cursor=first["next_cursor"])
            if first["next_cursor"] is not None
            else None
        )
        witness = provider.connection.execute(
            "SELECT source_language,target_language,source_bytes FROM entries "
            "ORDER BY row_id LIMIT 1"
        ).fetchone()
        exact = None
        pair = None
        if witness is not None:
            exact = core.exact_title(
                snapshot_id, str(witness[0]), bytes(witness[2]), limit=3
            )
            if witness[1] is not None:
                pair = core.pair(
                    snapshot_id, str(witness[0]), str(witness[1]), limit=3
                )
        basis = {
            "schema": "hapa.language.legacy-query-backup-oracle.v1",
            "snapshot_id": snapshot_id,
            "first_scan_page": first,
            "second_scan_page": second,
            "exact_witness": exact,
            "pair_witness": pair,
            "coverage": core.coverage(snapshot_id),
            "health": core.health(snapshot_id),
            "query_plans": core.query_plan_audit(),
            "network_required": False,
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
        }
        if basis["health"].get("ok") is not True or basis["query_plans"].get("ok") is not True:
            raise FullDataBackupError(
                "legacy_query_provider_invalid",
                "registered legacy provider failed health or query-plan verification",
            )
        return {**basis, "oracle_sha256": _sha256_json(basis)}
    finally:
        core.close()


def _registered_legacy_query_closure(
    state_root: Path, registration: Mapping[str, Any]
) -> Dict[str, Any]:
    relative = _legacy_query_provider_relative(registration)
    root = state_root / PurePosixPath(relative)
    if not _inside(root, state_root):
        raise FullDataBackupError(
            "legacy_query_provider_path_invalid",
            "a legacy query provider escapes the selected state root",
        )
    try:
        provider = LegacySnapshotIndex(root)
    except (CorpusQueryError, OSError) as exc:
        raise FullDataBackupError(
            "legacy_query_provider_invalid",
            "a registered legacy query provider does not deeply verify",
        ) from exc
    try:
        coverage = provider.coverage()
        if (
            provider.snapshot_id != registration["snapshot_id"]
            or provider.receipt["receipt_sha256"]
            != registration["provider_receipt_sha256"]
            or provider.receipt["index_content_sha256"]
            != registration["provider_content_sha256"]
            or provider.receipt["row_count"] != registration["row_count"]
            or _sha256_json(coverage) != registration["coverage_sha256"]
        ):
            raise FullDataBackupError(
                "legacy_query_provider_drift",
                "registered legacy query provider differs from its registration",
            )
        receipt_sha256 = str(provider.receipt["receipt_sha256"])
        content_sha256 = str(provider.receipt["index_content_sha256"])
        row_count = int(provider.receipt["row_count"])
        storage_profile = str(provider.storage_profile)
        oracle = _legacy_query_oracle(provider)
    except FullDataBackupError:
        raise
    except (CorpusQueryError, KeyError, TypeError, ValueError, sqlite3.Error) as exc:
        raise FullDataBackupError(
            "legacy_query_provider_invalid",
            "a registered legacy query provider cannot satisfy the offline query oracle",
        ) from exc
    finally:
        provider.close()
    sources = [
        {
            "source_path": root / "receipt.json",
            "path": relative + "/receipt.json",
            "scope": "legacy_query_snapshot_receipt",
            "role": "provider_receipt",
        },
        {
            "source_path": root / "index.sqlite3",
            "path": relative + "/index.sqlite3",
            "scope": "legacy_query_snapshot_database",
            "role": "provider_database",
        },
    ]
    return {
        "snapshot_id": registration["snapshot_id"],
        "registration_receipt_sha256": registration["receipt_sha256"],
        "provider_receipt_sha256": receipt_sha256,
        "provider_content_sha256": content_sha256,
        "row_count": row_count,
        "storage_profile": storage_profile,
        "provider_path": relative,
        "query_oracle": oracle,
        "sources": sources,
    }


def _legacy_query_audit(
    state_root: Path, members: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    registrations = _legacy_query_registrations(state_root / "receipts" / "diff")
    selected_members = {
        str(member["path"]): member
        for member in members
        if member.get("scope") in _LEGACY_QUERY_SCOPES
    }
    if not registrations:
        if selected_members:
            raise FullDataBackupError(
                "legacy_query_members_unregistered",
                "legacy query members have no registration authority",
            )
        basis = {
            "schema": _LEGACY_QUERY_AUDIT_SCHEMA,
            "status": "not_present",
            "registered_snapshot_count": 0,
            "snapshots": [],
        }
        return {**basis, "closure_sha256": _sha256_json(basis)}
    expected_paths = set()
    snapshots = []
    for registration in registrations:
        closure = _registered_legacy_query_closure(state_root, registration)
        provider_members = []
        for source in closure.pop("sources"):
            member = selected_members.get(source["path"])
            if member is None or member.get("scope") != source["scope"]:
                raise FullDataBackupError(
                    "legacy_query_member_missing",
                    "registered legacy query provider is absent from the full-data cut",
                )
            expected_paths.add(source["path"])
            provider_members.append(
                {
                    "path": source["path"],
                    "scope": source["scope"],
                    "role": source["role"],
                    "sha256": member["sha256"],
                    "byte_length": member["byte_length"],
                }
            )
        snapshots.append(
            {
                **closure,
                "provider_members": sorted(
                    provider_members, key=lambda item: (item["role"], item["path"])
                ),
            }
        )
    if set(selected_members) != expected_paths:
        raise FullDataBackupError(
            "legacy_query_member_closure_inexact",
            "full-data cut has unrelated or missing legacy query members",
        )
    snapshots.sort(key=lambda item: item["snapshot_id"])
    basis = {
        "schema": _LEGACY_QUERY_AUDIT_SCHEMA,
        "status": "included",
        "registered_snapshot_count": len(snapshots),
        "snapshots": snapshots,
    }
    return {**basis, "closure_sha256": _sha256_json(basis)}


def _sql_value(value: Any) -> Any:
    if value is None:
        return ["null", None]
    if isinstance(value, bytes):
        return ["blob", value.hex()]
    if isinstance(value, str):
        return ["text", value]
    if isinstance(value, int):
        return ["integer", str(value)]
    if isinstance(value, float):
        return ["real", value.hex()]
    raise FullDataBackupError("unsupported_sql_value", "corpus contains an unsupported SQLite value")


def _quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _table_digest(connection: sqlite3.Connection, tables: Sequence[str]) -> Dict[str, Any]:
    digest = hashlib.sha256()
    row_count = 0
    for table in tables:
        info = connection.execute("PRAGMA table_info(%s)" % _quoted_identifier(table)).fetchall()
        if not info:
            raise FullDataBackupError("corpus_schema_incomplete", "a required corpus table is absent")
        columns = [str(row[1]) for row in info]
        primary = [str(row[1]) for row in sorted(info, key=lambda item: int(item[5])) if int(row[5])]
        order = primary or columns
        query = "SELECT %s FROM %s ORDER BY %s" % (
            ",".join(_quoted_identifier(column) for column in columns),
            _quoted_identifier(table),
            ",".join(_quoted_identifier(column) for column in order),
        )
        digest.update((canonical_json({"table": table, "columns": columns}) + "\n").encode("utf-8"))
        for row in connection.execute(query):
            record = [_sql_value(item) for item in row]
            digest.update((canonical_json(record) + "\n").encode("utf-8"))
            row_count += 1
    return {"sha256": digest.hexdigest(), "row_count": row_count, "empty": row_count == 0}


def _corpus_audit(path: Path) -> Dict[str, Any]:
    _hash_file(path)
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_open_failed", "corpus snapshot is unreadable") from exc
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity != "ok":
            raise FullDataBackupError("corpus_integrity_failed", "corpus SQLite integrity failed")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise FullDataBackupError("corpus_foreign_key_failed", "corpus foreign keys do not verify")
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != CORPUS_APPLICATION_ID:
            raise FullDataBackupError("corpus_application_mismatch", "corpus application identity is invalid")
        if schema_version > CORPUS_SCHEMA_VERSION:
            raise FullDataBackupError("corpus_schema_newer", "corpus schema is newer than this runtime")
        planes = {
            name: _table_digest(connection, tables)
            for name, tables in sorted(_CORPUS_PLANES.items())
        }
        basis = {
            "schema": "hapa.language.full-data-recovery-claims.v1",
            "application_id": application_id,
            "schema_version": schema_version,
            "planes": planes,
        }
        basis["claims_sha256"] = _sha256_json(basis)
        return basis
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_audit_failed", "corpus snapshot audit failed") from exc
    finally:
        connection.close()


def _corpus_artifact_digests(path: Path) -> set:
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_open_failed", "corpus snapshot is unreadable") from exc
    try:
        result = {str(row[0]) for row in connection.execute(
            "SELECT DISTINCT artifact_sha256 FROM dataset_files ORDER BY artifact_sha256"
        )}
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_audit_failed", "corpus artifact closure is unreadable") from exc
    finally:
        connection.close()
    if any(_DIGEST_RE.fullmatch(value) is None for value in result):
        raise FullDataBackupError("corpus_artifact_identity_invalid", "corpus artifact identity is invalid")
    return result


def _record_domain_digest(domain: str, value: Mapping[str, Any]) -> str:
    """Re-derive an opportunity-index record identity without opening it live."""

    marker = domain.encode("ascii")
    payload = canonical_json(value).encode("utf-8")
    digest = hashlib.sha256()
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)
    return digest.hexdigest()


def _sqlite_schema_fingerprint(connection: sqlite3.Connection) -> Tuple[Tuple[Any, ...], ...]:
    rows = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE type IN ('table','index','trigger') AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type,name"
    ).fetchall()
    return tuple(tuple(row) for row in rows)


def _expected_storage_fingerprint(partition: str) -> Tuple[Tuple[Any, ...], ...]:
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(COMMON_SCHEMA)
        connection.executescript(
            PRIVATE_SCHEMA if partition == "private" else PUBLIC_SCHEMA
        )
        return _sqlite_schema_fingerprint(connection)
    finally:
        connection.close()


_STORAGE_SCHEMA_FINGERPRINTS = {
    partition: _expected_storage_fingerprint(partition)
    for partition in sorted(PARTITIONS)
}


def _storage_schema_audit(path: Path, partition: str) -> Dict[str, Any]:
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
        connection.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        raise FullDataBackupError(
            "application_event_ledger_invalid",
            "application event-ledger schema is unreadable",
        ) from exc
    try:
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise FullDataBackupError(
                "application_event_ledger_invalid",
                "application event-ledger foreign keys do not verify",
            )
        observed = _sqlite_schema_fingerprint(connection)
        if observed != _STORAGE_SCHEMA_FINGERPRINTS[partition]:
            raise FullDataBackupError(
                "application_event_ledger_invalid",
                "application event-ledger schema fingerprint is invalid",
            )
        return {
            "schema_fingerprint_sha256": hashlib.sha256(
                canonical_json(observed).encode("utf-8")
            ).hexdigest(),
            "foreign_key_check": "ok",
        }
    except sqlite3.Error as exc:
        raise FullDataBackupError(
            "application_event_ledger_invalid",
            "application event-ledger schema audit failed",
        ) from exc
    finally:
        connection.close()


def _expected_opportunity_index_fingerprint() -> Tuple[Tuple[Any, ...], ...]:
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(_INDEX_SCHEMA)
        return _sqlite_schema_fingerprint(connection)
    finally:
        connection.close()


_OPPORTUNITY_INDEX_SCHEMA_FINGERPRINT = _expected_opportunity_index_fingerprint()


def _opportunity_index_audit(
    path: Path,
    *,
    immutable: bool = True,
    catalog_candidates: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """Deep-audit the immutable M8 index without mutating or migrating it."""

    _hash_file(path)
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri()
            + ("?mode=ro&immutable=1" if immutable else "?mode=ro"),
            uri=True,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        raise FullDataBackupError(
            "opportunity_index_open_failed", "opportunity evidence index is unreadable"
        ) from exc
    try:
        if str(connection.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise FullDataBackupError(
                "opportunity_index_integrity_failed",
                "opportunity evidence index SQLite integrity failed",
            )
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise FullDataBackupError(
                "opportunity_index_foreign_key_failed",
                "opportunity evidence index foreign keys do not verify",
            )
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != INDEX_APPLICATION_ID or schema_version != INDEX_SCHEMA_VERSION:
            raise FullDataBackupError(
                "opportunity_index_identity_invalid",
                "opportunity evidence index identity is invalid",
            )
        if _sqlite_schema_fingerprint(connection) != _OPPORTUNITY_INDEX_SCHEMA_FINGERPRINT:
            raise FullDataBackupError(
                "opportunity_index_schema_invalid",
                "opportunity evidence index schema fingerprint is invalid",
            )
        metadata_rows = connection.execute(
            "SELECT schema_id,schema_version,mode,catalog_sha256 "
            "FROM index_metadata ORDER BY singleton"
        ).fetchall()
        if len(metadata_rows) != 1:
            raise FullDataBackupError(
                "opportunity_index_metadata_invalid",
                "opportunity evidence index metadata is not a singleton",
            )
        schema_id, metadata_version, mode, catalog_sha256 = tuple(metadata_rows[0])
        if schema_id != INDEX_SCHEMA_ID or int(metadata_version) != INDEX_SCHEMA_VERSION:
            raise FullDataBackupError(
                "opportunity_index_metadata_invalid",
                "opportunity evidence index metadata identity is invalid",
            )
        if mode not in {"production", "synthetic_fixture"}:
            raise FullDataBackupError(
                "opportunity_index_metadata_invalid",
                "opportunity evidence index mode is invalid",
            )
        if (
            (mode == "production" and (
                not isinstance(catalog_sha256, str)
                or _DIGEST_RE.fullmatch(catalog_sha256) is None
            ))
            or (mode == "synthetic_fixture" and catalog_sha256 is not None)
        ):
            raise FullDataBackupError(
                "opportunity_index_metadata_invalid",
                "opportunity evidence index catalog binding is invalid",
            )
        selected_catalog: Optional[Mapping[str, Any]] = None
        if mode == "production":
            for candidate in catalog_candidates:
                try:
                    normalized_candidate = validate_evidence_source_catalog(candidate)
                except (TypeError, ValueError):
                    continue
                if catalog_digest(normalized_candidate) == catalog_sha256:
                    selected_catalog = normalized_candidate
                    break
            if selected_catalog is None:
                raise FullDataBackupError(
                    "opportunity_index_catalog_unavailable",
                    "production opportunity index lacks its exact backed-up source catalog",
                )

        table_contracts = (
            (
                "lexical_senses",
                "sense_id",
                "hapa.language.lexical-sense-evidence.v1",
                (
                    "sense_id", "language", "part_of_speech", "scope_id",
                    "source_id", "source_revision", "independence_key", "mode",
                ),
            ),
            (
                "usage_evidence",
                "usage_id",
                "hapa.language.usage-evidence.v1",
                (
                    "usage_id", "sense_id", "language", "usage_branch",
                    "register_scope", "frequency_status", "occurrence_count",
                    "dispersion_status", "document_hit_count", "source_id",
                    "source_revision", "independence_key", "mode",
                ),
            ),
            (
                "alignment_edges",
                "alignment_id",
                "hapa.language.concept-alignment-edge.v1",
                (
                    "alignment_id", "source_sense_id", "target_sense_id",
                    "source_language", "target_language", "relationship", "scope_id",
                    "support_kind", "source_id", "source_revision", "independence_key",
                    "mode",
                ),
            ),
        )
        counts: Dict[str, int] = {}
        content_digest = hashlib.sha256()
        content_digest.update(b"hapa.language.full-data-opportunity-index-content.v1\n")
        content_digest.update(
            (canonical_json({"mode": mode, "catalog_sha256": catalog_sha256}) + "\n").encode(
                "utf-8"
            )
        )
        for table, identifier, domain, columns in table_contracts:
            rows = connection.execute(
                "SELECT %s,record_sha256,record_json,%s FROM %s ORDER BY %s"
                % (
                    _quoted_identifier(identifier),
                    ",".join(_quoted_identifier(column) for column in columns),
                    _quoted_identifier(table),
                    _quoted_identifier(identifier),
                )
            )
            table_count = 0
            for row in rows:
                table_count += 1
                try:
                    record = json.loads(
                        str(row["record_json"]),
                        object_pairs_hook=_reject_duplicate_keys,
                        parse_constant=_reject_nonfinite,
                    )
                except (TypeError, json.JSONDecodeError, FullDataBackupError) as exc:
                    raise FullDataBackupError(
                        "opportunity_index_record_invalid",
                        "opportunity evidence index contains invalid record JSON",
                    ) from exc
                if not isinstance(record, Mapping) or canonical_json(record) != row["record_json"]:
                    raise FullDataBackupError(
                        "opportunity_index_record_invalid",
                        "opportunity evidence index record JSON is not canonical",
                    )
                _assert_no_secret_fields(record)
                binding = record.get("source_binding")
                if not isinstance(binding, Mapping):
                    raise FullDataBackupError(
                        "opportunity_index_record_invalid",
                        "opportunity evidence index source binding is invalid",
                    )
                if table == "lexical_senses":
                    try:
                        validated_record = validate_lexical_sense_record(
                            record,
                            mode=str(mode),
                            source_catalog=selected_catalog,
                        )
                    except (TypeError, ValueError) as exc:
                        raise FullDataBackupError(
                            "opportunity_index_record_invalid",
                            "opportunity evidence index lexical record is invalid",
                        ) from exc
                    expected_columns = (
                        validated_record.get("sense_id"), validated_record.get("language"),
                        validated_record.get("part_of_speech"), validated_record.get("scope_id"),
                        binding.get("source_id"), binding.get("source_revision"),
                        binding.get("independence_key"), mode,
                    )
                elif table == "usage_evidence":
                    try:
                        validated_record = validate_usage_evidence_record(
                            record,
                            mode=str(mode),
                            source_catalog=selected_catalog,
                        )
                    except (TypeError, ValueError) as exc:
                        raise FullDataBackupError(
                            "opportunity_index_record_invalid",
                            "opportunity evidence index usage record is invalid",
                        ) from exc
                    frequency = record.get("frequency_observation")
                    dispersion = record.get("dispersion_observation")
                    if not isinstance(frequency, Mapping) or not isinstance(dispersion, Mapping):
                        raise FullDataBackupError(
                            "opportunity_index_record_invalid",
                            "opportunity evidence index observations are invalid",
                        )
                    expected_columns = (
                        record.get("usage_id"), record.get("sense_id"), record.get("language"),
                        record.get("usage_branch"), record.get("register_scope"),
                        frequency.get("status"), frequency.get("occurrence_count"),
                        dispersion.get("status"), dispersion.get("document_hit_count"),
                        binding.get("source_id"), binding.get("source_revision"),
                        binding.get("independence_key"), mode,
                    )
                else:
                    try:
                        validated_record = validate_alignment_edge_record(
                            record,
                            mode=str(mode),
                            source_catalog=selected_catalog,
                        )
                    except (TypeError, ValueError) as exc:
                        raise FullDataBackupError(
                            "opportunity_index_record_invalid",
                            "opportunity evidence index alignment record is invalid",
                        ) from exc
                    expected_columns = (
                        record.get("alignment_id"), record.get("source_sense_id"),
                        record.get("target_sense_id"), record.get("source_language"),
                        record.get("target_language"), record.get("relationship"),
                        record.get("scope_id"), record.get("support_kind"),
                        binding.get("source_id"), binding.get("source_revision"),
                        binding.get("independence_key"), mode,
                    )
                actual_columns = tuple(row[column] for column in columns)
                record_sha256 = str(row["record_sha256"])
                if (
                    dict(validated_record) != dict(record)
                    or actual_columns != expected_columns
                    or str(row[identifier]) != str(record.get(identifier))
                    or _record_domain_digest(domain, record) != record_sha256
                ):
                    raise FullDataBackupError(
                        "opportunity_index_record_invalid",
                        "opportunity evidence index record bindings do not verify",
                    )
                content_digest.update(
                    (
                        canonical_json(
                            [table, str(row[identifier]), record_sha256]
                        )
                        + "\n"
                    ).encode("utf-8")
                )
            counts[table] = table_count
        content_sha256 = content_digest.hexdigest()
        return {
            "schema": "hapa.language.full-data-opportunity-index-audit.v1",
            "status": "included",
            "application_id": application_id,
            "schema_version": schema_version,
            "mode": mode,
            "catalog_sha256": catalog_sha256,
            "counts": counts,
            "content_sha256": content_sha256,
            "ok": True,
        }
    except sqlite3.Error as exc:
        raise FullDataBackupError(
            "opportunity_index_audit_failed",
            "opportunity evidence index audit failed",
        ) from exc
    finally:
        connection.close()


def _data_foundation_job_audit(
    member_root: Path, members: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    job_members = [
        item for item in members
        if str(item.get("path", "")).startswith(_DATA_FOUNDATION_JOB_PREFIX)
        or item.get("scope") == _DATA_FOUNDATION_JOB_SCOPE
    ]
    digests: List[str] = []
    for member in job_members:
        logical = str(member.get("path", ""))
        parts = PurePosixPath(logical).parts
        if (
            member.get("scope") != _DATA_FOUNDATION_JOB_SCOPE
            or len(parts) != 3
            or parts[:2] != ("data-foundation", "jobs")
            or not parts[-1].endswith(".json")
        ):
            raise FullDataBackupError(
                "data_foundation_job_path_invalid",
                "managed data-foundation jobs use one closed state-root path",
            )
        value = _read_json(member_root / PurePosixPath(logical))
        _assert_no_secret_fields(value)
        expected_fields = {
            "schema_version", "job_id", "operation", "status", "created_at",
            "command_sha256", "result_sha256", "result", "privacy_class",
            "export_class", "job_sha256",
        }
        basis = dict(value)
        supplied = basis.pop("job_sha256", None)
        result = value.get("result")
        custody = (value.get("privacy_class"), value.get("export_class"))
        if (
            set(value) != expected_fields
            or value.get("schema_version") != _DATA_FOUNDATION_JOB_SCHEMA
            or value.get("status") != "completed"
            or not isinstance(value.get("job_id"), str)
            or not str(value["job_id"]).startswith("data-foundation-job:sha256:")
            or _DIGEST_RE.fullmatch(
                str(value["job_id"])[len("data-foundation-job:sha256:"):]
            ) is None
            or _SAFE_ID_RE.fullmatch(str(value.get("operation", ""))) is None
            or not isinstance(value.get("created_at"), str)
            or not str(value["created_at"]).endswith("Z")
            or not isinstance(result, Mapping)
            or not isinstance(value.get("command_sha256"), str)
            or _DIGEST_RE.fullmatch(str(value["command_sha256"])) is None
            or value.get("result_sha256") != _sha256_json(result)
            or supplied != _sha256_json(basis)
            or custody not in {("local", "conditional"), ("local_private", "never")}
        ):
            raise FullDataBackupError(
                "data_foundation_job_invalid",
                "managed data-foundation job receipt does not verify",
            )
        digests.append(str(supplied))
    summary = {
        "schema": "hapa.language.full-data-job-recovery-audit.v1",
        "status": "included" if job_members else "not_present",
        "job_count": len(job_members),
        "job_sha256s": sorted(digests),
        "plaintext_owner_backup": bool(job_members),
        "ok": True,
    }
    summary["audit_sha256"] = _sha256_json(summary)
    return summary


def _scope_summary(members: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, int]]:
    result: Dict[str, Dict[str, int]] = {}
    for member in members:
        scope = str(member["scope"])
        current = result.setdefault(scope, {"member_count": 0, "logical_bytes": 0, "allocated_bytes": 0})
        current["member_count"] += 1
        current["logical_bytes"] += int(member["byte_length"])
        current["allocated_bytes"] += int(member["allocated_bytes"])
    return {key: result[key] for key in sorted(result)}


def _artifact_audit(member_root: Path) -> Dict[str, Any]:
    objects = 0
    metadata_count = 0
    logical_bytes = 0
    by_class: Dict[str, int] = {"raw": 0, "derived": 0}
    artifacts = member_root / "artifacts"
    if not artifacts.exists():
        return {
            "objects": 0,
            "metadata": 0,
            "logical_bytes": 0,
            "by_class": by_class,
        }
    for artifact_class in ("raw", "derived"):
        metadata_root = artifacts / artifact_class / "metadata"
        if not metadata_root.exists():
            continue
        for metadata_path in _walk_regular(metadata_root):
            metadata = _read_json(metadata_path)
            digest = metadata_path.name[:-5] if metadata_path.name.endswith(".json") else ""
            if (
                _DIGEST_RE.fullmatch(digest) is None
                or metadata_path.parent.name != digest[:2]
                or metadata.get("schema_version") != "hapa.language.artifact.v1"
                or metadata.get("digest") != digest
                or metadata.get("artifact_class") != artifact_class
                or metadata.get("digest_algorithm") != "sha256"
                or metadata.get("artifact_id")
                != "urn:hapa:language:artifact:%s:sha256:%s" % (artifact_class, digest)
            ):
                raise FullDataBackupError("artifact_metadata_invalid", "artifact metadata identity is invalid")
            basis = {key: value for key, value in metadata.items() if key != "record_digest"}
            if metadata.get("record_digest") != _sha256_json(basis):
                raise FullDataBackupError("artifact_metadata_invalid", "artifact metadata digest is invalid")
            export_class = metadata.get("export_class")
            privacy_class = metadata.get("privacy_class")
            if export_class == "never":
                raise FullDataBackupError(
                    "artifact_rights_blocked",
                    "an artifact selected for full-data custody forbids private backup",
                )
            if isinstance(privacy_class, str) and not privacy_class.startswith("public"):
                if export_class != "private_backup":
                    raise FullDataBackupError(
                        "artifact_rights_blocked",
                        "a private artifact lacks private-backup authority",
                    )
            content = artifacts / artifact_class / "sha256" / digest[:2] / digest
            observed_digest, observed_bytes, _ = _hash_file(content)
            if (
                observed_digest != digest
                or metadata.get("byte_length") != observed_bytes
                or metadata.get("availability", {}).get("state") != "available"
            ):
                raise FullDataBackupError("artifact_closure_invalid", "artifact object and metadata do not agree")
            metadata_count += 1
            objects += 1
            logical_bytes += observed_bytes
            by_class[artifact_class] += 1
    return {
        "objects": objects,
        "metadata": metadata_count,
        "logical_bytes": logical_bytes,
        "by_class": by_class,
    }


class FullDataBackupManager:
    """Create, verify, and stage-restore exact full-data v3 bundles."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        catalog_paths: Optional[Mapping[str, Union[str, Path]]] = None,
        receipt_roots: Optional[Mapping[str, Union[str, Path]]] = None,
        private_annotation_root: Optional[Union[str, Path]] = None,
        reserve_bytes: int = DEFAULT_RESERVE_BYTES,
        max_logical_bytes: int = DEFAULT_MAX_LOGICAL_BYTES,
        legacy_manager: Optional[BackupManager] = None,
        capacity_control_root: Optional[Union[str, Path]] = None,
    ) -> None:
        self.state_root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
        _real_directory(self.state_root)
        if isinstance(reserve_bytes, bool) or not isinstance(reserve_bytes, int) or reserve_bytes < 0:
            raise FullDataBackupError("invalid_reserve", "reserve_bytes must be a nonnegative integer")
        if (
            isinstance(max_logical_bytes, bool)
            or not isinstance(max_logical_bytes, int)
            or not 0 < max_logical_bytes <= ABSOLUTE_MAX_LOGICAL_BYTES
        ):
            raise FullDataBackupError(
                "invalid_limit",
                "max_logical_bytes must be positive and no greater than the 256 GiB supported ceiling",
            )
        self.reserve_bytes = reserve_bytes
        self.max_logical_bytes = max_logical_bytes
        self.capacity_control_root = canonical_capacity_control_root(
            capacity_control_root
        )
        if _inside(self.capacity_control_root, self.state_root) or _inside(
            self.state_root, self.capacity_control_root
        ):
            raise FullDataBackupError(
                "capacity_control_replaceable",
                "capacity coordination and replaceable application state must be disjoint",
            )
        if catalog_paths is None:
            data = asset_root("data")
            catalog_paths = {
                "wikidict-source-catalog": data / "wikidict" / "source-catalog.json",
                "evidence-source-catalog": data / "evidence" / "source-catalog.json",
            }
        self.catalog_paths = {
            _safe_name(name, "catalog name"): Path(path).expanduser().absolute()
            for name, path in catalog_paths.items()
        }
        if set(receipt_roots or {}).difference(_RECEIPT_SCOPES):
            raise FullDataBackupError("invalid_receipt_scope", "receipt roots use a closed scope vocabulary")
        configured_receipts = dict(receipt_roots or {})
        self.receipt_roots = {
            scope: Path(configured_receipts.get(scope, self.state_root / "receipts" / scope)).expanduser().absolute()
            for scope in _RECEIPT_SCOPES
        }
        self.private_annotation_root = Path(
            private_annotation_root
            if private_annotation_root is not None
            else self.state_root / "private-annotations"
        ).expanduser().absolute()
        for label, selected in [
            *[("catalog", path) for path in self.catalog_paths.values()],
            *[("receipt", path) for path in self.receipt_roots.values()],
            ("private_annotation", self.private_annotation_root),
        ]:
            if _inside(self.capacity_control_root, selected) or _inside(
                selected, self.capacity_control_root
            ):
                raise FullDataBackupError(
                    "capacity_control_source_overlap",
                    "capacity coordination must be disjoint from every external %s source"
                    % label,
                )
        self.legacy_manager = legacy_manager or BackupManager(self.state_root)
        if (
            Path(self.legacy_manager.state_root).resolve(strict=True)
            != self.state_root.resolve(strict=True)
        ):
            raise FullDataBackupError(
                "legacy_manager_root_mismatch",
                "application database snapshots must come from the selected state root",
            )
        self.data_foundation_root = self.state_root / "data-foundation"
        self.data_foundation_jobs_root = self.data_foundation_root / "jobs"
        self.opportunity_index_path = (
            self.data_foundation_root / "opportunity-evidence.sqlite"
        )

    @staticmethod
    def _add_tree_specs(
        specs: List[Dict[str, Any]], root: Path, logical_prefix: str, scope: str
    ) -> None:
        if not root.exists() and not root.is_symlink():
            return
        for path in _walk_regular(root):
            relative = path.relative_to(root).as_posix()
            logical = _safe_logical_path(logical_prefix + "/" + relative)
            digest, length, allocated = _hash_file(path)
            specs.append(
                {
                    "source_path": path,
                    "path": logical,
                    "scope": scope,
                    "sha256": digest,
                    "byte_length": length,
                    "source_allocated_bytes": allocated,
                    "structured": path.suffix.lower() == ".json",
                }
            )

    @staticmethod
    def _add_one_spec(
        specs: List[Dict[str, Any]],
        source: Path,
        logical: str,
        scope: str,
        *,
        structured: bool,
    ) -> None:
        digest, length, allocated = _hash_file(source)
        specs.append(
            {
                "source_path": source,
                "path": _safe_logical_path(logical),
                "scope": scope,
                "sha256": digest,
                "byte_length": length,
                "source_allocated_bytes": allocated,
                "structured": structured,
            }
        )

    def _add_current_refresh_specs(self, specs: List[Dict[str, Any]]) -> None:
        """Select only registered immutable current providers and their closure."""

        registrations = _current_registrations(self.receipt_roots["diff"])
        selected: Dict[str, Dict[str, Any]] = {}
        for registration in registrations:
            closure = _registered_current_closure(self.state_root, registration)
            for source in closure["sources"]:
                logical = str(source["path"])
                prior = selected.get(logical)
                if prior is not None and prior != source:
                    raise FullDataBackupError(
                        "current_member_conflict",
                        "registered current snapshots select conflicting source members",
                    )
                selected[logical] = source
        for logical in sorted(selected):
            source = selected[logical]
            self._add_one_spec(
                specs,
                source["source_path"],
                logical,
                source["scope"],
                structured=source["scope"].endswith("_receipt"),
            )

    def _add_legacy_query_specs(self, specs: List[Dict[str, Any]]) -> None:
        """Select exact bytes for every state-relative registered legacy provider."""

        registrations = _legacy_query_registrations(self.receipt_roots["diff"])
        selected: Dict[str, Dict[str, Any]] = {}
        for registration in registrations:
            closure = _registered_legacy_query_closure(self.state_root, registration)
            for source in closure["sources"]:
                logical = str(source["path"])
                prior = selected.get(logical)
                if prior is not None and prior != source:
                    raise FullDataBackupError(
                        "legacy_query_member_conflict",
                        "registered legacy providers select conflicting source members",
                    )
                selected[logical] = source
        for logical in sorted(selected):
            source = selected[logical]
            self._add_one_spec(
                specs,
                source["source_path"],
                logical,
                source["scope"],
                structured=source["scope"] == "legacy_query_snapshot_receipt",
            )

    def _source_specs(self, corpus: CorpusStore) -> List[Dict[str, Any]]:
        specs: List[Dict[str, Any]] = []
        references: Dict[str, set] = {"raw": set(), "derived": set()}
        acquisition = self.state_root / "acquisition"
        staging = acquisition / "staging"
        if staging.exists() or staging.is_symlink():
            if _walk_regular(staging):
                raise FullDataBackupError(
                    "acquisition_in_progress",
                    "full-data publication is blocked while resumable acquisition staging is non-empty",
                )
        self._add_tree_specs(specs, acquisition / "jobs", "acquisition/jobs", "acquisition_job_receipt")
        self._add_tree_specs(
            specs,
            acquisition / "quarantine",
            "acquisition/quarantine",
            "acquisition_quarantine_receipt",
        )
        for name, path in sorted(self.catalog_paths.items()):
            if path.suffix.lower() != ".json":
                raise FullDataBackupError("catalog_not_json", "catalog custody must be canonical JSON")
            digest, length, allocated = _hash_file(path)
            value = _read_json(path)
            _assert_no_secret_fields(value)
            specs.append(
                {
                    "source_path": path,
                    "path": _safe_logical_path("resources/catalogs/%s.json" % name),
                    "scope": "source_catalog",
                    "sha256": digest,
                    "byte_length": length,
                    "source_allocated_bytes": allocated,
                    "structured": True,
                }
            )
        for scope, root in sorted(self.receipt_roots.items()):
            self._add_tree_specs(
                specs, root, "receipts/%s" % scope, "%s_receipt" % scope
            )
        self._add_current_refresh_specs(specs)
        self._add_legacy_query_specs(specs)
        if self.data_foundation_root.exists() or self.data_foundation_root.is_symlink():
            _real_directory(self.data_foundation_root)
        if self.data_foundation_jobs_root.exists() or self.data_foundation_jobs_root.is_symlink():
            files = _walk_regular(self.data_foundation_jobs_root)
            if any(
                path.parent != self.data_foundation_jobs_root
                or path.suffix.lower() != ".json"
                for path in files
            ):
                raise FullDataBackupError(
                    "data_foundation_job_path_invalid",
                    "managed data-foundation jobs must be direct canonical JSON receipts",
                )
            self._add_tree_specs(
                specs,
                self.data_foundation_jobs_root,
                "data-foundation/jobs",
                _DATA_FOUNDATION_JOB_SCOPE,
            )
        # Select content only from closed acquisition/corpus/receipt references.
        # The ArtifactStore is shared with unrelated media and learner content;
        # recursively sweeping it would violate retention and secret boundaries.
        for spec in specs:
            if spec["structured"]:
                value = _read_json(spec["source_path"])
                _assert_no_secret_fields(value)
                _merge_artifact_references(references, _artifact_references(value))
        connection = corpus.connect()
        try:
            for row in connection.execute(
                "SELECT DISTINCT artifact_sha256 FROM dataset_files ORDER BY artifact_sha256"
            ):
                digest = str(row[0])
                if _DIGEST_RE.fullmatch(digest) is None:
                    raise FullDataBackupError(
                        "corpus_artifact_identity_invalid",
                        "corpus dataset file has an invalid artifact identity",
                    )
                references["raw"].add(digest)
        finally:
            connection.close()
        artifacts = self.state_root / "artifacts"
        for artifact_class in ("raw", "derived"):
            for digest in sorted(references[artifact_class]):
                for component in (
                    artifacts,
                    artifacts / artifact_class,
                    artifacts / artifact_class / "sha256",
                    artifacts / artifact_class / "sha256" / digest[:2],
                    artifacts / artifact_class / "metadata",
                    artifacts / artifact_class / "metadata" / digest[:2],
                ):
                    _real_directory(component)
                content = artifacts / artifact_class / "sha256" / digest[:2] / digest
                metadata = (
                    artifacts
                    / artifact_class
                    / "metadata"
                    / digest[:2]
                    / (digest + ".json")
                )
                self._add_one_spec(
                    specs,
                    content,
                    "artifacts/%s/sha256/%s/%s" % (artifact_class, digest[:2], digest),
                    "%s_artifact_object" % artifact_class,
                    structured=False,
                )
                self._add_one_spec(
                    specs,
                    metadata,
                    "artifacts/%s/metadata/%s/%s.json"
                    % (artifact_class, digest[:2], digest),
                    "%s_artifact_metadata" % artifact_class,
                    structured=True,
                )
        if self.private_annotation_root.exists() or self.private_annotation_root.is_symlink():
            files = _walk_regular(self.private_annotation_root)
            if any(path.suffix.lower() not in {".age", ".enc"} for path in files):
                raise FullDataBackupError(
                    "private_annotation_rights_blocked",
                    "private annotation backup is permitted only for encrypted custody",
                )
            self._add_tree_specs(
                specs,
                self.private_annotation_root,
                "private-annotations",
                "encrypted_private_annotation",
            )
        seen: set = set()
        for spec in specs:
            if spec["path"] in seen:
                raise FullDataBackupError("member_collision", "two sources map to one backup member")
            seen.add(spec["path"])
            if spec["structured"]:
                _assert_no_secret_fields(_read_json(spec["source_path"]))
        self._validate_artifact_pairing(specs)
        return sorted(specs, key=lambda item: item["path"])

    @staticmethod
    def _preflight_sqlite_source(path: Path) -> os.stat_result:
        descriptor, details = _open_regular(path)
        os.close(descriptor)
        for suffix in ("-journal", "-shm", "-wal"):
            sidecar = Path(str(path) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                sidecar_descriptor, _sidecar_details = _open_regular(sidecar)
                os.close(sidecar_descriptor)
        return details

    def _opportunity_index_source(self) -> Optional[Path]:
        path = self.opportunity_index_path
        if not path.exists() and not path.is_symlink():
            return None
        _real_directory(self.data_foundation_root)
        self._preflight_sqlite_source(path)
        # Reject a live index with a wrong identity before capacity reservation.
        _opportunity_index_audit(
            path,
            immutable=False,
            catalog_candidates=[
                _read_json(candidate) for candidate in self.catalog_paths.values()
            ],
        )
        return path

    @classmethod
    def _sqlite_estimate(cls, path: Path, *, absent_floor: int = 0) -> Tuple[int, int]:
        if not path.exists() and not path.is_symlink():
            return absent_floor, 0
        details = cls._preflight_sqlite_source(path)
        logical = int(details.st_size)
        allocated = _allocated_bytes(details)
        for suffix in ("-journal", "-shm", "-wal"):
            sidecar = Path(str(path) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                descriptor, sidecar_details = _open_regular(sidecar)
                os.close(descriptor)
                logical += int(sidecar_details.st_size)
                allocated += _allocated_bytes(sidecar_details)
        return max(logical, absent_floor), allocated

    @staticmethod
    def _validate_artifact_pairing(specs: Sequence[Mapping[str, Any]]) -> None:
        paths = {str(spec["path"]): spec for spec in specs}
        for spec in specs:
            parts = PurePosixPath(str(spec["path"])).parts
            if len(parts) < 5 or parts[0] != "artifacts":
                continue
            artifact_class, area = parts[1], parts[2]
            name = parts[-1]
            if area == "sha256":
                if _DIGEST_RE.fullmatch(name) is None or name[:2] != parts[-2]:
                    raise FullDataBackupError("artifact_path_invalid", "artifact object path is invalid")
                if spec["sha256"] != name:
                    raise FullDataBackupError("artifact_digest_mismatch", "artifact content identity does not verify")
                metadata = "artifacts/%s/metadata/%s/%s.json" % (artifact_class, name[:2], name)
                if metadata not in paths:
                    raise FullDataBackupError("artifact_metadata_missing", "artifact object metadata is absent")
            elif area == "metadata":
                digest = name[:-5] if name.endswith(".json") else ""
                if _DIGEST_RE.fullmatch(digest) is None or digest[:2] != parts[-2]:
                    raise FullDataBackupError("artifact_path_invalid", "artifact metadata path is invalid")

    @staticmethod
    def _validate_member_authorities(members: Sequence[Mapping[str, Any]]) -> None:
        """Reject any member outside the closed v3 state-root projection."""

        for member in members:
            logical = str(member.get("path", ""))
            scope = str(member.get("scope", ""))
            parts = PurePosixPath(logical).parts
            allowed = False
            if logical == "corpus/%s" % CORPUS_DATABASE_NAME:
                allowed = scope == "corpus_sqlite_backup_image"
            elif logical in _APPLICATION_MEMBER_SCOPES:
                allowed = scope == _APPLICATION_MEMBER_SCOPES[logical]
            elif logical == _OPPORTUNITY_INDEX_PATH:
                allowed = scope == _OPPORTUNITY_INDEX_SCOPE
            elif logical.startswith(_DATA_FOUNDATION_JOB_PREFIX):
                allowed = scope == _DATA_FOUNDATION_JOB_SCOPE
            elif len(parts) >= 3 and parts[:2] == ("acquisition", "jobs"):
                allowed = scope == "acquisition_job_receipt"
            elif len(parts) >= 3 and parts[:2] == ("acquisition", "quarantine"):
                allowed = scope == "acquisition_quarantine_receipt"
            elif len(parts) == 3 and parts[:2] == ("resources", "catalogs"):
                allowed = scope == "source_catalog" and parts[-1].endswith(".json")
            elif len(parts) >= 3 and parts[0] == "receipts" and parts[1] in _RECEIPT_SCOPES:
                allowed = scope == "%s_receipt" % parts[1]
            elif parts[:2] == ("wikidict-current-refresh", "receipts"):
                allowed = (
                    len(parts) == 3
                    and scope == "current_refresh_acquisition_receipt"
                    and parts[-1].endswith(".json")
                    and _DIGEST_RE.fullmatch(parts[-1][:-5]) is not None
                )
            elif parts[:3] == (
                "wikidict-current-refresh",
                "objects",
                "sha256",
            ):
                allowed = (
                    len(parts) == 5
                    and scope == "current_refresh_artifact_object"
                    and _DIGEST_RE.fullmatch(parts[-1]) is not None
                    and parts[-2] == parts[-1][:2]
                )
            elif parts[:3] == (
                "wikidict-current-refresh",
                "snapshots",
                "sha256",
            ):
                valid_address = (
                    len(parts) == 6
                    and _DIGEST_RE.fullmatch(parts[-2]) is not None
                    and parts[-3] == parts[-2][:2]
                )
                allowed = valid_address and (
                    (
                        parts[-1] == "receipt.json"
                        and scope == "current_refresh_snapshot_receipt"
                    )
                    or (
                        parts[-1] == "graph.sqlite3"
                        and scope == "current_refresh_snapshot_database"
                    )
                )
            elif parts[:2] == ("wikidict-query-core", "indexes"):
                provider_relative = PurePosixPath(*parts[:-1]).as_posix()
                try:
                    _legacy_query_provider_relative(
                        {
                            "provider_locator": {
                                "kind": "state_relative",
                                "path": provider_relative,
                            }
                        }
                    )
                    valid_provider = True
                except FullDataBackupError:
                    valid_provider = False
                allowed = valid_provider and (
                    (
                        parts[-1] == "receipt.json"
                        and scope == "legacy_query_snapshot_receipt"
                    )
                    or (
                        parts[-1] == "index.sqlite3"
                        and scope == "legacy_query_snapshot_database"
                    )
                )
            elif len(parts) >= 2 and parts[0] == "private-annotations":
                allowed = (
                    scope == "encrypted_private_annotation"
                    and PurePosixPath(logical).suffix.lower() in {".age", ".enc"}
                )
            elif len(parts) >= 5 and parts[0] == "artifacts":
                artifact_class, area = parts[1], parts[2]
                allowed = (
                    artifact_class in {"raw", "derived"}
                    and area in {"sha256", "metadata"}
                    and scope == "%s_artifact_%s" % (
                        artifact_class,
                        "object" if area == "sha256" else "metadata",
                    )
                )
            if not allowed:
                raise FullDataBackupError(
                    "member_authority_invalid",
                    "backup member is outside the closed v3 source authority",
                )

    @staticmethod
    def _copy_bytes(
        source: Path,
        destination: Path,
        expected_sha256: str,
        expected_bytes: int,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source_descriptor, source_details = _open_regular(source)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        destination_descriptor = -1
        digest = hashlib.sha256()
        length = 0
        try:
            destination_descriptor = os.open(str(destination), flags, 0o600)
            if progress is not None:
                progress()
            while True:
                chunk = os.read(source_descriptor, CHUNK_BYTES)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(destination_descriptor, view)
                    if written <= 0:
                        raise FullDataBackupError("copy_stalled", "backup copy made no progress")
                    view = view[written:]
                digest.update(chunk)
                length += len(chunk)
                if progress is not None:
                    progress()
            os.fchmod(destination_descriptor, 0o600)
            os.fsync(destination_descriptor)
            if progress is not None:
                progress()
        finally:
            os.close(source_descriptor)
            if destination_descriptor >= 0:
                os.close(destination_descriptor)
        current = source.lstat()
        if (
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
        ) != (
            source_details.st_dev,
            source_details.st_ino,
            source_details.st_size,
            source_details.st_mtime_ns,
        ):
            raise FullDataBackupError("file_changed", "a managed file changed while it was copied")
        if digest.hexdigest() != expected_sha256 or length != expected_bytes:
            raise FullDataBackupError("source_changed", "source bytes changed after inventory")
        copied_digest, copied_length, allocated = _hash_file(
            destination, progress=progress
        )
        if copied_digest != expected_sha256 or copied_length != expected_bytes:
            raise FullDataBackupError("copy_verification_failed", "copied bytes do not verify")
        return {"copy_method": "byte_copy", "allocated_bytes": allocated}

    @staticmethod
    def _try_apfs_clone(
        source: Path,
        destination: Path,
        expected_sha256: str,
        expected_bytes: int,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        if progress is not None:
            progress()
        if source.stat().st_dev != destination.parent.stat().st_dev:
            return None
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source_before = source.lstat()
        if not stat.S_ISREG(source_before.st_mode) or source_before.st_nlink != 1:
            raise FullDataBackupError("unsafe_file", "clone source is not single-link regular custody")
        try:
            completed = subprocess.run(
                ["/bin/cp", "-c", str(source), str(destination)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
            return None
        if progress is not None:
            progress()
        os.chmod(str(destination), 0o600)
        destination_details = destination.lstat()
        source_after = source.lstat()
        if (
            source_before.st_dev,
            source_before.st_ino,
            source_before.st_size,
            source_before.st_mtime_ns,
        ) != (
            source_after.st_dev,
            source_after.st_ino,
            source_after.st_size,
            source_after.st_mtime_ns,
        ):
            raise FullDataBackupError("file_changed", "clone source changed during publication")
        if destination_details.st_ino == source_after.st_ino or destination_details.st_nlink != 1:
            raise FullDataBackupError("hardlink_rejected", "clone publication produced shared link identity")
        digest, length, allocated = _hash_file(destination, progress=progress)
        if digest != expected_sha256 or length != expected_bytes:
            raise FullDataBackupError("clone_verification_failed", "cloned bytes do not verify")
        return {"copy_method": "apfs_clone", "allocated_bytes": allocated}

    @staticmethod
    def _snapshot_corpus_online(
        source: CorpusStore,
        destination: Path,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        incoming = source.connect()
        target = sqlite3.connect(str(destination))
        try:
            incoming.backup(
                target,
                pages=256,
                progress=(
                    None
                    if progress is None
                    else lambda _status, _remaining, _total: progress()
                ),
            )
            target.commit()
            if str(target.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                raise FullDataBackupError("corpus_integrity_failed", "SQLite online backup failed integrity")
            target.execute("PRAGMA journal_mode=DELETE")
            target.commit()
        finally:
            target.close()
            incoming.close()
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(destination) + suffix).unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)
        descriptor, details = _open_regular(destination)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return {"copy_method": "sqlite_online_backup", "allocated_bytes": _allocated_bytes(details)}

    @classmethod
    def _snapshot_sqlite_online(
        cls,
        source: Path,
        destination: Path,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        """Create a consistent snapshot of the fixed local evidence-index path."""

        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, source_details = _open_regular(source)
        incoming: Optional[sqlite3.Connection] = None
        target: Optional[sqlite3.Connection] = None
        try:
            cls._preflight_sqlite_source(source)
            incoming = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
            incoming.execute("PRAGMA query_only=ON")
            current = source.lstat()
            if (current.st_dev, current.st_ino) != (
                source_details.st_dev,
                source_details.st_ino,
            ):
                raise FullDataBackupError(
                    "sqlite_source_replaced", "managed SQLite source identity changed"
                )
            target = sqlite3.connect(str(destination))
            incoming.backup(
                target,
                pages=256,
                progress=(
                    None
                    if progress is None
                    else lambda _status, _remaining, _total: progress()
                ),
            )
            target.commit()
            if str(target.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                raise FullDataBackupError(
                    "sqlite_snapshot_integrity_failed",
                    "managed SQLite online backup failed integrity",
                )
            target.execute("PRAGMA journal_mode=DELETE")
            target.commit()
        except sqlite3.Error as exc:
            raise FullDataBackupError(
                "sqlite_snapshot_failed", "managed SQLite online backup failed"
            ) from exc
        finally:
            if target is not None:
                target.close()
            if incoming is not None:
                incoming.close()
            os.close(descriptor)
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                Path(str(destination) + suffix).unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)
        target_descriptor, details = _open_regular(destination)
        try:
            os.fsync(target_descriptor)
        finally:
            os.close(target_descriptor)
        return {
            "copy_method": "sqlite_online_backup",
            "allocated_bytes": _allocated_bytes(details),
        }

    def _snapshot_application_state(
        self,
        member_root: Path,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> List[Dict[str, Any]]:
        """Snapshot the fixed Storage and Card-plane authorities via v2 hardening."""

        created: List[Dict[str, Any]] = []
        try:
            for partition in sorted(PARTITIONS):
                logical = "database/%s" % DATABASE_FILENAMES[partition]
                destination = member_root / PurePosixPath(logical)
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                self.legacy_manager._snapshot(
                    partition, destination, progress=progress
                )
                digest, length, allocated = _hash_file(
                    destination, progress=progress
                )
                created.append(
                    {
                        "path": logical,
                        "scope": _APPLICATION_MEMBER_SCOPES[logical],
                        "byte_length": length,
                        "sha256": digest,
                        "allocated_bytes": allocated,
                        "copy_method": "sqlite_online_backup",
                    }
                )
            logical = "card-plane/outbox.sqlite3"
            destination = member_root / PurePosixPath(logical)
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.legacy_manager._snapshot_card_plane(
                destination, progress=progress
            )
            digest, length, allocated = _hash_file(
                destination, progress=progress
            )
            created.append(
                {
                    "path": logical,
                    "scope": _APPLICATION_MEMBER_SCOPES[logical],
                    "byte_length": length,
                    "sha256": digest,
                    "allocated_bytes": allocated,
                    "copy_method": "sqlite_online_backup",
                }
            )
        except (OSError, sqlite3.Error, BackupError) as exc:
            raise FullDataBackupError(
                "application_snapshot_failed",
                "application event-ledger or Card-plane snapshot failed",
            ) from exc
        return created

    def _application_state_audit(
        self, member_root: Path, members: Sequence[Mapping[str, Any]]
    ) -> Dict[str, Any]:
        by_path = {str(item.get("path", "")): item for item in members}
        expected_paths = set(_APPLICATION_MEMBER_SCOPES)
        present_paths = expected_paths.intersection(by_path)
        claimed_paths = {
            str(item.get("path", ""))
            for item in members
            if item.get("scope") in set(_APPLICATION_MEMBER_SCOPES.values())
        }
        if not present_paths and not claimed_paths:
            return {
                "schema": "hapa.language.full-data-application-recovery-audit.v1",
                "status": "legacy_v3_not_included",
                "plaintext_owner_backup": False,
                "ok": True,
            }
        if present_paths != expected_paths or claimed_paths != expected_paths:
            raise FullDataBackupError(
                "application_snapshot_incomplete",
                "application recovery snapshots must be an exact three-member closure",
            )
        for logical, scope in _APPLICATION_MEMBER_SCOPES.items():
            if by_path[logical].get("scope") != scope:
                raise FullDataBackupError(
                    "application_snapshot_scope_invalid",
                    "application recovery snapshot scope is invalid",
                )
        audits: Dict[str, Dict[str, Any]] = {}
        event_ids: Dict[str, set] = {}
        selected_verifier = self.legacy_manager.verifier
        for partition in sorted(PARTITIONS):
            logical = "database/%s" % DATABASE_FILENAMES[partition]
            audit = _database_audit(
                member_root / PurePosixPath(logical),
                partition,
                verifier=selected_verifier,
                require_public_signatures=selected_verifier is not None,
            )
            event_ids[partition] = set(audit.pop("event_ids", []))
            audit.update(
                _storage_schema_audit(
                    member_root / PurePosixPath(logical), partition
                )
            )
            audits[partition] = audit
            if audit.get("ok") is not True:
                raise FullDataBackupError(
                    "application_event_ledger_invalid",
                    "application event-ledger recovery audit failed",
                )
        overlap = event_ids.get("private", set()).intersection(
            event_ids.get("public", set())
        )
        if overlap:
            raise FullDataBackupError(
                "application_privacy_partition_overlap",
                "an event identity crosses private and public recovery partitions",
            )
        card = _card_plane_audit(member_root / "card-plane" / "outbox.sqlite3")
        if card.get("ok") is not True:
            raise FullDataBackupError(
                "card_plane_snapshot_invalid", "Card-plane recovery audit failed"
            )
        audits["card_plane"] = card
        result = {
            "schema": "hapa.language.full-data-application-recovery-audit.v1",
            "status": "included",
            "plaintext_owner_backup": True,
            "partitions": audits,
            "cross_partition_event_overlap_count": 0,
            "ok": True,
        }
        result["audit_sha256"] = _sha256_json(result)
        return result

    @staticmethod
    def _opportunity_index_member_audit(
        member_root: Path, members: Sequence[Mapping[str, Any]]
    ) -> Dict[str, Any]:
        matching = [
            item for item in members
            if item.get("path") == _OPPORTUNITY_INDEX_PATH
            or item.get("scope") == _OPPORTUNITY_INDEX_SCOPE
        ]
        if not matching:
            return {
                "schema": "hapa.language.full-data-opportunity-index-audit.v1",
                "status": "not_present",
                "ok": True,
            }
        if (
            len(matching) != 1
            or matching[0].get("path") != _OPPORTUNITY_INDEX_PATH
            or matching[0].get("scope") != _OPPORTUNITY_INDEX_SCOPE
        ):
            raise FullDataBackupError(
                "opportunity_index_member_invalid",
                "opportunity evidence index uses one closed state-root path",
            )
        catalogs = [
            _read_json(member_root / PurePosixPath(str(item["path"])))
            for item in members
            if item.get("scope") == "source_catalog"
        ]
        return _opportunity_index_audit(
            member_root / PurePosixPath(_OPPORTUNITY_INDEX_PATH),
            catalog_candidates=catalogs,
        )

    @staticmethod
    def _checkpoint_offline_corpus(source: CorpusStore) -> None:
        """Close the WAL cut before cloning an operator-declared offline DB.

        The explicit offline declaration is authority to checkpoint, not proof
        that another process is stopped.  SQLite still supplies the lock and a
        nonzero busy result fails closed.  SHM may remain as rebuildable cache;
        only a nonempty WAL would contain bytes absent from the main image.
        """

        connection = source.connect()
        try:
            row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            connection.close()
        if row is None or int(row[0]) != 0:
            raise FullDataBackupError(
                "offline_checkpoint_busy",
                "offline corpus checkpoint could not acquire a complete SQLite cut",
            )
        wal = Path(str(source.path) + "-wal")
        if wal.exists() and wal.lstat().st_size != 0:
            raise FullDataBackupError(
                "offline_checkpoint_incomplete",
                "offline corpus retains committed WAL bytes after checkpoint",
            )

    def _cleanup_stale_stages(self, parent: Path, prefix: str) -> int:
        for candidate in sorted(parent.glob(prefix + "*")):
            details = candidate.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                raise FullDataBackupError("unsafe_staging_entry", "stale staging entry is unsafe")
            # A name prefix is not custody.  Older stages have no durable
            # operation marker or remembered inode, so automatic deletion
            # could destroy an unrelated replacement.  Leave the evidence
            # visible for explicit operator triage.
            raise FullDataBackupError(
                "stale_stage_ownership_unproven",
                "stale backup stage has no verifiable operation ownership",
            )
        return 0

    def _capacity_receipt(
        self,
        destination_parent: Path,
        source_specs: Sequence[Mapping[str, Any]],
        corpus_estimate: int,
        *,
        clone_eligible: bool,
        managed_sqlite_estimate: int = 0,
        managed_sqlite_allocated: int = 0,
    ) -> Dict[str, Any]:
        source_logical = sum(int(spec["byte_length"]) for spec in source_specs)
        source_allocated = (
            sum(int(spec["source_allocated_bytes"]) for spec in source_specs)
            + managed_sqlite_allocated
        )
        logical = source_logical + corpus_estimate + managed_sqlite_estimate
        measurement = dict(_shared_capacity_probe(destination_parent))
        immediately_free = int(measurement["immediately_free_bytes"])
        important = measurement["important_usage_available_bytes"]
        available = max(immediately_free, int(important or 0))
        guard = _reserve_guard(self.reserve_bytes)
        # The shared reservation always holds the complete byte-copy worst case,
        # even when APFS clone publication is initially eligible.  Reclaimable
        # important-use capacity may fund the peak, while immediate free space
        # must independently preserve the untouched reserve plus its guard.
        working = logical
        required = self.reserve_bytes + guard + working
        immediate_ok = immediately_free >= self.reserve_bytes + guard
        size_ok = logical <= self.max_logical_bytes
        free_ok = immediate_ok and available >= required
        rejection_reason = (
            None
            if size_ok and free_ok
            else "logical_bytes_estimate_exceeds_configured_ceiling"
            if not size_ok
            else "measured_live_free_space_would_breach_reserve"
        )
        receipt = {
            "schema": "hapa.language.full-data-capacity-receipt.v3",
            "logical_bytes_estimate": logical,
            "logical_size_ceiling_bytes": self.max_logical_bytes,
            "absolute_supported_ceiling_bytes": ABSOLUTE_MAX_LOGICAL_BYTES,
            "logical_size_policy": "explicit_large_foundation_ceiling",
            "logical_size_within_ceiling": size_ok,
            "live_free_space_sufficient": free_ok,
            "rejection_reason": rejection_reason,
            "ok": size_ok and free_ok,
            "free_space_measured_independently_from_logical_ceiling": True,
            "source_allocated_bytes_reported": source_allocated,
            "volume_total_bytes": int(measurement["volume_total_bytes"]),
            "free_bytes_before": immediately_free,
            "immediately_free_bytes": immediately_free,
            "important_usage_available_bytes": important,
            "estimated_reclaimable_bytes": measurement[
                "estimated_reclaimable_bytes"
            ],
            "important_usage_measurement": measurement[
                "important_usage_measurement"
            ],
            "reserve_bytes": self.reserve_bytes,
            "untouched_reserve_bytes": self.reserve_bytes,
            "effective_untouched_reserve_bytes": self.reserve_bytes,
            "reserve_guard_bytes": guard,
            "build_peak_bytes": logical,
            "active_reserved_peak_bytes_before": 0,
            "active_reserved_peak_bytes_after": logical,
            "working_headroom_bytes": working,
            "required_free_bytes": required,
            "available_for_start_bytes": available,
            "capacity_basis": (
                "macos_important_usage_with_immediate_reserve"
                if important is not None
                else "immediately_free_conservative_fallback"
            ),
            "immediate_reserve_sufficient": immediate_ok,
            "accounting_basis": "logical_byte_copy_worst_case_shared_reservation",
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
            "reservation_receipt_sha256": None,
            "measured_at": None,
            "expires_at": None,
            "shared_reservation_recorded": False,
            "reservation_receipt_authority_scope": EMBEDDED_CAPACITY_AUTHORITY_SCOPE,
        }
        if not size_ok:
            raise FullDataBackupError(
                "backup_limit_exceeded",
                "full-data logical size exceeds its configured ceiling",
                capacity_receipt=receipt,
            )
        if not free_ok:
            raise FullDataBackupError(
                "insufficient_free_space",
                "full-data backup would breach its reserve",
                capacity_receipt=receipt,
            )
        return receipt

    def _require_byte_fallback_capacity(self, parent: Path, remaining_bytes: int) -> None:
        measurement = dict(_shared_capacity_probe(parent))
        immediately_free = int(measurement["immediately_free_bytes"])
        important = measurement["important_usage_available_bytes"]
        available = max(immediately_free, int(important or 0))
        guard = _reserve_guard(self.reserve_bytes)
        if (
            immediately_free < self.reserve_bytes + guard
            or available < self.reserve_bytes + guard + remaining_bytes
        ):
            raise FullDataBackupError(
                "clone_fallback_capacity_unavailable",
                "APFS clone fallback would breach the configured reserve",
            )

    @staticmethod
    def _capacity_progress(capacity_lease: Any, *, force: bool = False) -> None:
        """Translate a lease guard into the backup module's typed boundary."""

        try:
            capacity_lease.check(force=force)
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc

    @staticmethod
    def _acquisition_audit(member_root: Path) -> Dict[str, Any]:
        jobs = member_root / "acquisition" / "jobs"
        quarantine = member_root / "acquisition" / "quarantine"
        verified_jobs = 0
        quarantine_receipts = 0
        logical_objects = 0
        license_members = 0
        readme_members = 0
        if quarantine.exists():
            for path in _walk_regular(quarantine):
                receipt = _read_json(path)
                _assert_no_secret_fields(receipt)
                receipt_digest = receipt.get("receipt_digest")
                basis = {
                    key: value for key, value in receipt.items() if key != "receipt_digest"
                }
                if receipt_digest != _sha256_json(basis):
                    raise FullDataBackupError(
                        "acquisition_receipt_invalid",
                        "quarantine acquisition receipt digest is invalid",
                    )
                quarantine_receipts += 1
        if not jobs.exists():
            return {
                "verified_jobs": 0,
                "quarantine_receipts": quarantine_receipts,
                "logical_objects": 0,
                "license_members": 0,
                "readme_members": 0,
            }
        for path in _walk_regular(jobs):
            receipt = _read_json(path)
            _assert_no_secret_fields(receipt)
            receipt_digest = receipt.get("receipt_digest")
            basis = {key: value for key, value in receipt.items() if key != "receipt_digest"}
            if receipt_digest != _sha256_json(basis):
                raise FullDataBackupError("acquisition_receipt_invalid", "acquisition receipt digest is invalid")
            if receipt.get("status") != "verified":
                continue
            snapshot = receipt.get("snapshot")
            if not isinstance(snapshot, Mapping) or not isinstance(snapshot.get("inventory"), list):
                raise FullDataBackupError("acquisition_receipt_invalid", "verified acquisition snapshot is incomplete")
            snapshot_basis = {
                key: value
                for key, value in snapshot.items()
                if key not in {"manifest_digest", "snapshot_id"}
            }
            manifest_digest = snapshot.get("manifest_digest")
            if manifest_digest != _sha256_json(snapshot_basis):
                raise FullDataBackupError("snapshot_manifest_invalid", "acquisition snapshot digest is invalid")
            if snapshot.get("snapshot_id") != "wikidict-snapshot-" + str(manifest_digest):
                raise FullDataBackupError("snapshot_identity_invalid", "acquisition snapshot identity is invalid")
            verified_jobs += 1
            roles: List[str] = []
            referenced: Dict[str, Dict[str, Any]] = {}
            for item in snapshot["inventory"]:
                if not isinstance(item, Mapping):
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot inventory row is invalid")
                digest = item.get("sha256")
                length = item.get("bytes")
                role = item.get("role")
                if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot object digest is invalid")
                if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot object length is invalid")
                object_path = member_root / "artifacts" / "raw" / "sha256" / digest[:2] / digest
                observed_digest, observed_length, _ = _hash_file(object_path)
                if observed_digest != digest or observed_length != length:
                    raise FullDataBackupError("snapshot_object_missing", "snapshot object closure does not verify")
                roles.append(str(role))
                logical_objects += 1
                group = referenced.setdefault(
                    digest,
                    {"source_paths": set(), "git_blob_oids": set()},
                )
                if not isinstance(item.get("source_path"), str) or not item["source_path"]:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot source path is invalid")
                if not isinstance(item.get("git_blob_oid"), str):
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot Git identity is invalid")
                group["source_paths"].add(item["source_path"])
                group["git_blob_oids"].add(item["git_blob_oid"])
            for digest, authority in referenced.items():
                metadata_path = (
                    member_root
                    / "artifacts"
                    / "raw"
                    / "metadata"
                    / digest[:2]
                    / (digest + ".json")
                )
                metadata = _read_json(metadata_path)
                source = metadata.get("source")
                extension = metadata.get("extensions", {}).get("dataset_snapshot", {})
                if (
                    not isinstance(source, Mapping)
                    or source.get("identifier") != receipt.get("source_id", snapshot.get("source_id"))
                    or set(source.get("source_paths", [])) != authority["source_paths"]
                    or source.get("git_blob_oid") not in authority["git_blob_oids"]
                    or len(authority["git_blob_oids"]) != 1
                    or metadata.get("license", {}).get("identifier") != "CC0-1.0"
                    or extension.get("snapshot_id") != snapshot.get("snapshot_id")
                    or extension.get("manifest_digest") != snapshot.get("manifest_digest")
                    or extension.get("source_manifest_digest")
                    != snapshot.get("source_manifest_digest")
                    or extension.get("closure_status") != "candidate_closure"
                ):
                    raise FullDataBackupError(
                        "artifact_lineage_mismatch",
                        "artifact metadata does not match acquisition authority",
                    )
            license_members += roles.count("license")
            readme_members += roles.count("readme")
            if "license" not in roles or "readme" not in roles:
                raise FullDataBackupError("license_readme_missing", "verified snapshot lacks license or README custody")
        return {
            "verified_jobs": verified_jobs,
            "quarantine_receipts": quarantine_receipts,
            "logical_objects": logical_objects,
            "license_members": license_members,
            "readme_members": readme_members,
        }

    def create(
        self,
        destination: Union[str, Path],
        *,
        operation_id: str,
        storage_intent: str = "auto",
        copy_strategy: str = "auto",
        source_offline: bool = False,
    ) -> Dict[str, Any]:
        operation_id = _safe_name(operation_id, "operation_id")
        if storage_intent not in {"auto", "same_device", "independent_storage"}:
            raise FullDataBackupError("invalid_storage_intent", "storage intent is invalid")
        if copy_strategy not in {"auto", "byte_copy", "apfs_clone"}:
            raise FullDataBackupError("invalid_copy_strategy", "copy strategy is invalid")
        destination_path = Path(destination).expanduser().absolute()
        if _inside(self.capacity_control_root, destination_path) or _inside(
            destination_path, self.capacity_control_root
        ):
            raise FullDataBackupError(
                "capacity_control_output_overlap",
                "capacity coordination and backup output must be disjoint",
            )
        if destination_path.exists() or destination_path.is_symlink():
            verification = self.verify(destination_path)
            live_current_ids = {
                item["snapshot_id"]
                for item in _current_registrations(self.receipt_roots["diff"])
            }
            backed_current_ids = {
                item["snapshot_id"]
                for item in verification.get("current_refresh_audit", {}).get(
                    "snapshots", []
                )
                if isinstance(item, Mapping)
            }
            live_legacy_ids = {
                item["snapshot_id"]
                for item in _legacy_query_registrations(
                    self.receipt_roots["diff"]
                )
            }
            backed_legacy_ids = {
                item["snapshot_id"]
                for item in verification.get("legacy_query_audit", {}).get(
                    "snapshots", []
                )
                if isinstance(item, Mapping)
            }
            if (
                verification.get("ok") is True
                and verification.get("manifest", {}).get("operation_id") == operation_id
                and verification.get("application_recovery_audit", {}).get("status")
                == "included"
                and live_current_ids == backed_current_ids
                and live_legacy_ids == backed_legacy_ids
            ):
                return {
                    "ok": True,
                    "idempotent": True,
                    "path": str(destination_path),
                    "backup_id": verification["manifest"]["backup_id"],
                    "manifest_digest": verification["manifest_digest"],
                    "storage": verification["manifest"]["storage"],
                    "application_recovery_audit": verification[
                        "application_recovery_audit"
                    ],
                    "opportunity_index_audit": verification[
                        "opportunity_index_audit"
                    ],
                    "data_foundation_job_audit": verification[
                        "data_foundation_job_audit"
                    ],
                    "current_refresh_audit": verification[
                        "current_refresh_audit"
                    ],
                    "legacy_query_audit": verification["legacy_query_audit"],
                    "capacity": verification["manifest"]["capacity"],
                }
            if (
                verification.get("ok") is True
                and verification.get("manifest", {}).get("operation_id")
                == operation_id
                and live_current_ids != backed_current_ids
            ):
                raise FullDataBackupError(
                    "existing_v3_current_refresh_mismatch",
                    "existing v3 does not contain the currently registered refresh closure; use a new destination",
                )
            if (
                verification.get("ok") is True
                and verification.get("manifest", {}).get("operation_id")
                == operation_id
                and live_legacy_ids != backed_legacy_ids
            ):
                raise FullDataBackupError(
                    "existing_v3_legacy_query_mismatch",
                    "existing v3 does not contain the currently registered legacy query closure; use a new destination",
                )
            if (
                verification.get("ok") is True
                and verification.get("manifest", {}).get("operation_id") == operation_id
            ):
                raise FullDataBackupError(
                    "legacy_v3_application_state_missing",
                    "existing v3 predates application-state closure; use a new destination",
                )
            raise FullDataBackupError("destination_exists", "backup destination already exists")
        parent = destination_path.parent
        _real_directory(parent, create=True)
        if _inside(destination_path, self.state_root):
            raise FullDataBackupError("destination_inside_state", "full-data backup must be outside live state")
        state_details = _real_directory(self.state_root)
        parent_details = _real_directory(parent)
        same_device = state_details.st_dev == parent_details.st_dev
        if storage_intent == "independent_storage" and same_device:
            raise FullDataBackupError(
                "independent_storage_unproven", "destination is on the same device as live state"
            )
        if same_device:
            storage_truth = "same_device_copy_not_device_loss_protection"
        elif storage_intent == "independent_storage":
            storage_truth = "independent_storage_operator_attested_distinct_device_observed"
        else:
            storage_truth = "distinct_device_observed_independence_not_attested"
        if storage_intent == "same_device" and not same_device:
            raise FullDataBackupError("storage_intent_mismatch", "destination is not on the live-state device")
        clone_eligible = same_device and copy_strategy in {"auto", "apfs_clone"}
        if copy_strategy == "apfs_clone" and not source_offline:
            raise FullDataBackupError(
                "offline_source_required", "APFS corpus cloning requires an explicitly offline source"
            )
        corpus = CorpusStore(self.state_root)
        integrity = corpus.integrity_audit()
        if integrity.get("ok") is not True:
            raise FullDataBackupError("live_corpus_invalid", "live corpus integrity audit failed")
        specs = self._source_specs(corpus)
        opportunity_index_source = self._opportunity_index_source()
        corpus_details = corpus.path.lstat()
        corpus_estimate = int(corpus_details.st_size)
        corpus_clone_safe = False
        if source_offline and copy_strategy in {"auto", "apfs_clone"}:
            self._checkpoint_offline_corpus(corpus)
            corpus_clone_safe = True
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(corpus.path) + suffix)
            if sidecar.exists():
                corpus_estimate += sidecar.lstat().st_size
        managed_sqlite_estimate = 0
        managed_sqlite_allocated = 0
        for partition in sorted(PARTITIONS):
            estimate, allocated = self._sqlite_estimate(
                self.legacy_manager.storage.path(partition), absent_floor=64 * 1024
            )
            managed_sqlite_estimate += estimate
            managed_sqlite_allocated += allocated
        card_estimate, card_allocated = self._sqlite_estimate(
            self.state_root / "card-plane" / "outbox.sqlite3",
            absent_floor=128 * 1024,
        )
        managed_sqlite_estimate += card_estimate
        managed_sqlite_allocated += card_allocated
        opportunity_index_estimate = 0
        if opportunity_index_source is not None:
            opportunity_index_estimate, index_allocated = self._sqlite_estimate(
                opportunity_index_source
            )
            managed_sqlite_estimate += opportunity_index_estimate
            managed_sqlite_allocated += index_allocated
        capacity = self._capacity_receipt(
            parent,
            specs,
            corpus_estimate,
            clone_eligible=clone_eligible and corpus_clone_safe,
            managed_sqlite_estimate=managed_sqlite_estimate,
            managed_sqlite_allocated=managed_sqlite_allocated,
        )
        capacity_lease = None
        try:
            capacity_lease = CapacityReservationCoordinator(
                self.capacity_control_root,
                create_registry=True,
            ).acquire(
                target_path=parent,
                operation_id=operation_id,
                operation_type="full_data_backup",
                # Reserve the byte-copy worst case even when APFS clone is
                # eligible; a later clone fallback must not overcommit the
                # device behind the coordinator's back.
                build_peak_bytes=int(capacity["logical_bytes_estimate"]),
                untouched_reserve_bytes=self.reserve_bytes,
                idempotency_key="full-data-backup:" + uuid.uuid4().hex,
            )
            capacity_lease.start_auto_renew()
        except CapacityReservationError as exc:
            if capacity_lease is not None:
                try:
                    capacity_lease.close()
                except CapacityReservationError:
                    pass
            raise _translate_capacity_error(exc) from exc
        except Exception as exc:
            if capacity_lease is not None:
                try:
                    capacity_lease.close()
                except CapacityReservationError:
                    pass
            raise FullDataBackupError(
                "capacity_reservation_start_failed",
                "capacity reservation heartbeat could not start",
            ) from exc
        assert capacity_lease is not None
        reservation_receipt = capacity_lease.receipt
        capacity.update(
            {
                "volume_total_bytes": reservation_receipt["volume_total_bytes"],
                "free_bytes_before": reservation_receipt[
                    "immediately_free_bytes"
                ],
                "immediately_free_bytes": reservation_receipt[
                    "immediately_free_bytes"
                ],
                "important_usage_available_bytes": reservation_receipt[
                    "important_usage_available_bytes"
                ],
                "estimated_reclaimable_bytes": reservation_receipt[
                    "estimated_reclaimable_bytes"
                ],
                "important_usage_measurement": reservation_receipt[
                    "important_usage_measurement"
                ],
                "build_peak_bytes": reservation_receipt["build_peak_bytes"],
                "untouched_reserve_bytes": reservation_receipt[
                    "untouched_reserve_bytes"
                ],
                "effective_untouched_reserve_bytes": reservation_receipt[
                    "effective_untouched_reserve_bytes"
                ],
                "reserve_guard_bytes": reservation_receipt[
                    "reserve_guard_bytes"
                ],
                "active_reserved_peak_bytes_before": reservation_receipt[
                    "active_reserved_peak_bytes_before"
                ],
                "active_reserved_peak_bytes_after": reservation_receipt[
                    "active_reserved_peak_bytes_after"
                ],
                "required_free_bytes": reservation_receipt[
                    "active_reserved_peak_bytes_after"
                ]
                + reservation_receipt["effective_untouched_reserve_bytes"]
                + reservation_receipt["reserve_guard_bytes"],
                "available_for_start_bytes": reservation_receipt[
                    "available_for_admission_bytes"
                ],
                "capacity_basis": reservation_receipt["capacity_basis"],
                "immediate_reserve_sufficient": True,
                "reservation_receipt_sha256": reservation_receipt[
                    "receipt_sha256"
                ],
                "reservation_receipt": dict(reservation_receipt),
                "measured_at": reservation_receipt["measured_at"],
                "expires_at": reservation_receipt["expires_at"],
                "shared_reservation_recorded": True,
                "reservation_receipt_authority_scope": EMBEDDED_CAPACITY_AUTHORITY_SCOPE,
            }
        )
        capacity_progress = lambda: self._capacity_progress(capacity_lease)
        prefix = ".full-data-stage-%s-" % hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:16]
        staging: Optional[Path] = None
        staging_identity: Optional[Tuple[int, int]] = None
        try:
            stale_cleaned = self._cleanup_stale_stages(parent, prefix)
            staging = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
            os.chmod(str(staging), 0o700)
            staging_identity = _path_identity(staging, kind="directory")
            self._capacity_progress(capacity_lease, force=True)
        except BaseException as original:
            cleanup_error: Optional[BaseException] = None
            if staging is not None and (
                staging.exists() or staging.is_symlink()
            ):
                try:
                    if staging_identity is None:
                        raise FullDataBackupError(
                            "backup_stage_ownership_unproven",
                            "initial stage identity was not captured",
                        )
                    _strict_remove_tree(
                        staging,
                        code="backup_initial_stage_cleanup_failed",
                        expected_identity=staging_identity,
                    )
                except BaseException as cleanup:
                    cleanup_error = cleanup
            try:
                capacity_lease.close()
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
            if cleanup_error is not None:
                _raise_cleanup_failure(
                    "backup_initialization_cleanup_failed",
                    "backup staging failure cleanup did not complete exactly",
                    original,
                    cleanup_error,
                )
            raise
        assert staging is not None
        try:
            member_root = staging / MEMBERS_DIRECTORY
            member_root.mkdir(mode=0o700)
            members: List[Dict[str, Any]] = []
            remaining = (
                sum(int(spec["byte_length"]) for spec in specs)
                + corpus_estimate
                + managed_sqlite_estimate
            )
            for spec in specs:
                capacity_progress()
                target = member_root / PurePosixPath(spec["path"])
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                copied: Optional[Dict[str, Any]] = None
                if clone_eligible and copy_strategy in {"auto", "apfs_clone"}:
                    copied = self._try_apfs_clone(
                        spec["source_path"],
                        target,
                        spec["sha256"],
                        spec["byte_length"],
                        progress=capacity_progress,
                    )
                    if copied is None and copy_strategy == "apfs_clone":
                        raise FullDataBackupError("apfs_clone_unavailable", "APFS clone publication failed")
                if copied is None:
                    self._require_byte_fallback_capacity(parent, remaining)
                    copied = self._copy_bytes(
                        spec["source_path"],
                        target,
                        spec["sha256"],
                        spec["byte_length"],
                        progress=capacity_progress,
                    )
                remaining -= int(spec["byte_length"])
                capacity_progress()
                members.append(
                    {
                        "path": spec["path"],
                        "scope": spec["scope"],
                        "byte_length": spec["byte_length"],
                        "sha256": spec["sha256"],
                        "allocated_bytes": copied["allocated_bytes"],
                        "copy_method": copied["copy_method"],
                    }
                )
            corpus_target = member_root / "corpus" / CORPUS_DATABASE_NAME
            corpus_target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            corpus_copy: Optional[Dict[str, Any]] = None
            if (
                clone_eligible
                and corpus_clone_safe
                and copy_strategy in {"auto", "apfs_clone"}
            ):
                corpus_digest, corpus_length, _ = _hash_file(
                    corpus.path, progress=capacity_progress
                )
                corpus_copy = self._try_apfs_clone(
                    corpus.path,
                    corpus_target,
                    corpus_digest,
                    corpus_length,
                    progress=capacity_progress,
                )
                if corpus_copy is None and copy_strategy == "apfs_clone":
                    raise FullDataBackupError("apfs_clone_unavailable", "APFS corpus clone failed")
            if corpus_copy is None:
                self._require_byte_fallback_capacity(parent, corpus_estimate)
                corpus_copy = self._snapshot_corpus_online(
                    corpus, corpus_target, progress=capacity_progress
                )
            capacity_progress()
            corpus_digest, corpus_length, corpus_allocated = _hash_file(
                corpus_target, progress=capacity_progress
            )
            corpus_claims = _corpus_audit(corpus_target)
            selected_raw_digests = {
                PurePosixPath(str(member["path"])).name
                for member in members
                if member["scope"] == "raw_artifact_object"
            }
            corpus_artifacts = _corpus_artifact_digests(corpus_target)
            if not corpus_artifacts.issubset(selected_raw_digests):
                raise FullDataBackupError(
                    "mixed_corpus_artifact_cut",
                    "corpus snapshot references an artifact outside the selected immutable cut",
                )
            members.append(
                {
                    "path": "corpus/%s" % CORPUS_DATABASE_NAME,
                    "scope": "corpus_sqlite_backup_image",
                    "byte_length": corpus_length,
                    "sha256": corpus_digest,
                    "allocated_bytes": corpus_allocated,
                    "copy_method": corpus_copy["copy_method"],
                }
            )
            remaining = max(0, remaining - corpus_estimate)
            self._require_byte_fallback_capacity(parent, remaining)
            application_members = self._snapshot_application_state(
                member_root, progress=capacity_progress
            )
            capacity_progress()
            members.extend(application_members)
            remaining = max(
                0,
                remaining - (managed_sqlite_estimate - opportunity_index_estimate),
            )
            if opportunity_index_source is not None:
                self._require_byte_fallback_capacity(parent, remaining)
                index_target = member_root / PurePosixPath(_OPPORTUNITY_INDEX_PATH)
                copied_index = self._snapshot_sqlite_online(
                    opportunity_index_source,
                    index_target,
                    progress=capacity_progress,
                )
                index_digest, index_length, index_allocated = _hash_file(
                    index_target, progress=capacity_progress
                )
                members.append(
                    {
                        "path": _OPPORTUNITY_INDEX_PATH,
                        "scope": _OPPORTUNITY_INDEX_SCOPE,
                        "byte_length": index_length,
                        "sha256": index_digest,
                        "allocated_bytes": index_allocated,
                        "copy_method": copied_index["copy_method"],
                    }
                )
                remaining = max(0, remaining - opportunity_index_estimate)
                capacity_progress()
            members.sort(key=lambda item: item["path"])
            self._validate_member_authorities(members)
            artifact_audit = _artifact_audit(member_root)
            acquisition_audit = self._acquisition_audit(member_root)
            application_audit = self._application_state_audit(member_root, members)
            opportunity_index_audit = self._opportunity_index_member_audit(
                member_root, members
            )
            data_foundation_job_audit = _data_foundation_job_audit(
                member_root, members
            )
            current_refresh_audit = _current_refresh_audit(member_root, members)
            legacy_query_audit = _legacy_query_audit(member_root, members)
            methods: Dict[str, int] = {}
            for member in members:
                methods[member["copy_method"]] = methods.get(member["copy_method"], 0) + 1
            manifest = {
                "format": FULL_DATA_BACKUP_FORMAT,
                "backup_id": "urn:hapa:language:full-data-backup:" + str(uuid.uuid4()),
                "operation_id": operation_id,
                "created_at": utc_now(),
                "storage": {
                    "truth": storage_truth,
                    "same_device": same_device,
                    "distinct_device_observed": not same_device,
                    "operator_attested_independent_storage": storage_intent == "independent_storage",
                    "independent_storage": (
                        not same_device and storage_intent == "independent_storage"
                    ),
                    "apfs_clone_is_same_device_cow_not_independent": any(
                        member["copy_method"] == "apfs_clone" for member in members
                    ),
                },
                "capacity": capacity,
                "protection": {
                    "bundle": "plaintext-owner-selected-copy",
                    "contains_private_data": True,
                    "application_state": "plaintext_owner_selected_snapshots",
                    "private_annotations": (
                        "encrypted_members_only"
                        if any(member["scope"] == "encrypted_private_annotation" for member in members)
                        else "not_present"
                    ),
                    "secrets": "excluded_fail_closed",
                },
                "members": members,
                "scope_summary": _scope_summary(members),
                "copy_summary": {
                    "methods": {key: methods[key] for key in sorted(methods)},
                    "logical_bytes": sum(int(member["byte_length"]) for member in members),
                    "allocated_bytes_reported": sum(int(member["allocated_bytes"]) for member in members),
                    "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
                },
                "corpus_recovery_claims": corpus_claims,
                "artifact_closure": artifact_audit,
                "acquisition_closure": acquisition_audit,
                "current_refresh_closure": current_refresh_audit,
                "legacy_query_closure": legacy_query_audit,
                "compatibility": {
                    "lighter_v2_format": BACKUP_FORMAT,
                    "v2_verification_and_restore_unchanged": True,
                    "v2_is_not_full_data": True,
                },
                "excluded": [
                    "bootstrap secrets",
                    "bearer tokens",
                    "identity private keys",
                    "sessions",
                    "mutable acquisition source cache",
                    "unregistered current-refresh snapshots and objects",
                    "current-refresh partials, locks, quarantine, and staging",
                    "unregistered legacy query providers and query staging",
                    "in-progress acquisition staging",
                    "unencrypted private annotations",
                ],
            }
            manifest_bytes = _json_bytes(manifest)
            manifest_path = staging / FULL_DATA_MANIFEST
            manifest_path.write_bytes(manifest_bytes)
            os.chmod(str(manifest_path), 0o600)
            digest = hashlib.sha256(manifest_bytes).hexdigest()
            digest_path = staging / FULL_DATA_MANIFEST_DIGEST
            digest_path.write_text(digest + "\n", encoding="ascii")
            os.chmod(str(digest_path), 0o600)
            for path in (manifest_path, digest_path):
                descriptor, _ = _open_regular(path)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            _fsync_directory(member_root)
            _fsync_directory(staging)
            verification = self.verify(staging, progress=capacity_progress)
            if verification.get("ok") is not True:
                raise FullDataBackupError("staged_verification_failed", "staged full-data bundle does not verify")
            self._capacity_progress(capacity_lease, force=True)
            published = False
            try:
                if destination_path.exists() or destination_path.is_symlink():
                    raise FullDataBackupError(
                        "backup_destination_appeared",
                        "backup destination appeared before publication",
                    )
                os.replace(str(staging), str(destination_path))
                published = True
                assert staging_identity is not None
                _require_path_identity(
                    destination_path,
                    staging_identity,
                    kind="directory",
                    code="backup_publication_identity_drift",
                )
                _fsync_directory(parent)
                self._capacity_progress(capacity_lease, force=True)
                # The destination name is reversible until the admission
                # release is durably appended.  Only a successful close makes
                # the verified bundle an operation commit.
                capacity_lease.close()
            except BaseException as original:
                if published:
                    try:
                        if not destination_path.exists() or destination_path.is_symlink():
                            raise FullDataBackupError(
                                "backup_rollback_missing",
                                "published backup is unavailable for rollback",
                            )
                        if staging.exists() or staging.is_symlink():
                            raise FullDataBackupError(
                                "backup_rollback_conflict",
                                "backup staging rollback path is occupied",
                            )
                        assert staging_identity is not None
                        _require_path_identity(
                            destination_path,
                            staging_identity,
                            kind="directory",
                            code="backup_rollback_identity_drift",
                        )
                        os.replace(str(destination_path), str(staging))
                        _fsync_directory(parent)
                    except BaseException as cleanup:
                        _raise_cleanup_failure(
                            "backup_publication_rollback_failed",
                            "backup publication could not be rolled back",
                            original,
                            cleanup,
                        )
                raise
            staging = Path()
            return {
                "ok": True,
                "idempotent": False,
                "path": str(destination_path),
                "backup_id": manifest["backup_id"],
                "manifest_digest": digest,
                "storage": manifest["storage"],
                "capacity": capacity,
                "copy_summary": manifest["copy_summary"],
                "application_recovery_audit": application_audit,
                "opportunity_index_audit": opportunity_index_audit,
                "data_foundation_job_audit": data_foundation_job_audit,
                "current_refresh_audit": current_refresh_audit,
                "legacy_query_audit": legacy_query_audit,
                "stale_stages_cleaned": stale_cleaned,
            }
        finally:
            original = sys.exc_info()[1]
            cleanup_error: Optional[BaseException] = None
            try:
                if str(staging) not in {"", "."} and (
                    staging.exists() or staging.is_symlink()
                ):
                    _strict_remove_tree(
                        staging, expected_identity=staging_identity
                    )
            except BaseException as cleanup:
                cleanup_error = cleanup
            try:
                capacity_lease.close()
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
            if cleanup_error is not None:
                if original is not None:
                    _raise_cleanup_failure(
                        "backup_failure_cleanup_failed",
                        "backup failure cleanup did not complete exactly",
                        original,
                        cleanup_error,
                    )
                raise cleanup_error

    create_backup = create

    def _format(self, bundle: Path) -> Optional[str]:
        manifest = bundle / FULL_DATA_MANIFEST
        try:
            value = _read_json(manifest)
        except FullDataBackupError:
            return None
        result = value.get("format")
        return str(result) if isinstance(result, str) else None

    def verify(
        self,
        backup_path: Union[str, Path],
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        if bundle.is_symlink() or not bundle.is_dir():
            return {"ok": False, "path": str(bundle), "errors": [{"error": "unsafe_backup_directory"}]}
        if self._format(bundle) == BACKUP_FORMAT:
            result = self.legacy_manager.verify(bundle)
            result["compatibility_mode"] = "legacy_v2"
            return result
        errors: List[Dict[str, Any]] = []
        try:
            top = {entry.name: entry for entry in os.scandir(bundle)}
            if set(top) != {FULL_DATA_MANIFEST, FULL_DATA_MANIFEST_DIGEST, MEMBERS_DIRECTORY}:
                raise FullDataBackupError("bundle_members_inexact", "bundle control members are inexact")
            for entry in top.values():
                details = entry.stat(follow_symlinks=False)
                if entry.name == MEMBERS_DIRECTORY:
                    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                        raise FullDataBackupError("unsafe_members_directory", "member root is unsafe")
                elif not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise FullDataBackupError("unsafe_control_member", "bundle control member is unsafe")
            manifest_path = bundle / FULL_DATA_MANIFEST
            digest_path = bundle / FULL_DATA_MANIFEST_DIGEST
            manifest_digest, _, _ = _hash_file(
                manifest_path, progress=progress
            )
            expected_digest = digest_path.read_text(encoding="ascii").strip()
            if expected_digest != manifest_digest or _DIGEST_RE.fullmatch(expected_digest) is None:
                raise FullDataBackupError("manifest_digest_mismatch", "manifest digest does not verify")
            manifest = _read_json(manifest_path)
            if manifest.get("format") != FULL_DATA_BACKUP_FORMAT:
                raise FullDataBackupError("unsupported_format", "full-data backup format is unsupported")
            expected_manifest_fields = {
                "format",
                "backup_id",
                "operation_id",
                "created_at",
                "storage",
                "capacity",
                "protection",
                "members",
                "scope_summary",
                "copy_summary",
                "corpus_recovery_claims",
                "artifact_closure",
                "acquisition_closure",
                "compatibility",
                "excluded",
            }
            manifest_fields = set(manifest)
            optional_closures = {"current_refresh_closure", "legacy_query_closure"}
            if not (
                expected_manifest_fields.issubset(manifest_fields)
                and manifest_fields.difference(expected_manifest_fields).issubset(
                    optional_closures
                )
            ):
                raise FullDataBackupError("manifest_fields_inexact", "manifest fields are not the closed v3 schema")
            if manifest_path.read_bytes() != _json_bytes(manifest):
                raise FullDataBackupError("manifest_not_canonical", "manifest JSON is not canonical")
            if not isinstance(manifest.get("backup_id"), str) or not manifest["backup_id"].startswith(
                "urn:hapa:language:full-data-backup:"
            ):
                raise FullDataBackupError("backup_identity_invalid", "backup identity is invalid")
            _safe_name(manifest.get("operation_id"), "operation_id")
            members = manifest.get("members")
            if not isinstance(members, list) or len(members) > 1_000_000:
                raise FullDataBackupError("member_manifest_invalid", "member manifest is invalid")
            expected: Dict[str, Mapping[str, Any]] = {}
            prior_path = ""
            for member in members:
                if not isinstance(member, Mapping):
                    raise FullDataBackupError("member_manifest_invalid", "member row is invalid")
                if set(member) != {
                    "path",
                    "scope",
                    "byte_length",
                    "sha256",
                    "allocated_bytes",
                    "copy_method",
                }:
                    raise FullDataBackupError("member_manifest_invalid", "member fields are inexact")
                path = _safe_logical_path(member.get("path"))
                if path <= prior_path or path in expected:
                    raise FullDataBackupError("member_order_invalid", "members must be uniquely sorted")
                prior_path = path
                if not isinstance(member.get("scope"), str) or not member["scope"]:
                    raise FullDataBackupError("member_scope_invalid", "member scope is invalid")
                if not isinstance(member.get("byte_length"), int) or isinstance(member.get("byte_length"), bool) or member["byte_length"] < 0:
                    raise FullDataBackupError("member_length_invalid", "member byte length is invalid")
                if not isinstance(member.get("allocated_bytes"), int) or isinstance(member.get("allocated_bytes"), bool) or member["allocated_bytes"] < 0:
                    raise FullDataBackupError("member_allocation_invalid", "member allocation is invalid")
                if not isinstance(member.get("sha256"), str) or _DIGEST_RE.fullmatch(member["sha256"]) is None:
                    raise FullDataBackupError("member_digest_invalid", "member digest is invalid")
                if member.get("copy_method") not in {"byte_copy", "apfs_clone", "sqlite_online_backup"}:
                    raise FullDataBackupError("copy_method_invalid", "member copy method is invalid")
                expected[path] = member
            actual_paths = {
                path.relative_to(bundle / MEMBERS_DIRECTORY).as_posix(): path
                for path in _walk_regular(bundle / MEMBERS_DIRECTORY)
            }
            if set(actual_paths) != set(expected):
                raise FullDataBackupError("member_closure_inexact", "bundle has missing or unexpected member bytes")
            for logical, member in expected.items():
                digest, length, allocated = _hash_file(
                    actual_paths[logical], progress=progress
                )
                if digest != member["sha256"] or length != member["byte_length"]:
                    raise FullDataBackupError("member_bytes_invalid", "bundle member bytes do not verify")
                if allocated != member["allocated_bytes"]:
                    # Allocated block counts may change after transport or source
                    # deletion.  The value is a creation receipt, not content
                    # identity; it must remain a valid nonnegative claim only.
                    pass
                if member["scope"].endswith("_receipt") or member["scope"] == "source_catalog":
                    _assert_no_secret_fields(_read_json(actual_paths[logical]))
                if member["scope"] == "encrypted_private_annotation" and actual_paths[logical].suffix.lower() not in {".age", ".enc"}:
                    raise FullDataBackupError("private_annotation_unencrypted", "private annotation member is not encrypted custody")
            self._validate_member_authorities(members)
            self._validate_artifact_pairing(members)
            application_audit = self._application_state_audit(
                bundle / MEMBERS_DIRECTORY, members
            )
            opportunity_index_audit = self._opportunity_index_member_audit(
                bundle / MEMBERS_DIRECTORY, members
            )
            data_foundation_job_audit = _data_foundation_job_audit(
                bundle / MEMBERS_DIRECTORY, members
            )
            if "current_refresh_closure" in manifest:
                current_refresh_audit = _current_refresh_audit(
                    bundle / MEMBERS_DIRECTORY, members
                )
                if current_refresh_audit != manifest.get("current_refresh_closure"):
                    raise FullDataBackupError(
                        "current_refresh_audit_mismatch",
                        "current refresh recovery closure does not verify",
                    )
            else:
                if any(
                    member.get("scope") in _CURRENT_REFRESH_SCOPES
                    for member in members
                ):
                    raise FullDataBackupError(
                        "current_refresh_manifest_missing",
                        "current refresh members require a closed recovery claim",
                    )
                current_refresh_audit = {
                    "schema": _CURRENT_REFRESH_AUDIT_SCHEMA,
                    "status": "legacy_v3_not_included",
                    "registered_snapshot_count": 0,
                    "production_snapshot_count": 0,
                    "synthetic_snapshot_count": 0,
                    "acquisition_receipt_count": 0,
                    "object_count": 0,
                    "snapshots": [],
                    "closure_sha256": None,
                }
            if "legacy_query_closure" in manifest:
                legacy_query_audit = _legacy_query_audit(
                    bundle / MEMBERS_DIRECTORY, members
                )
                if legacy_query_audit != manifest.get("legacy_query_closure"):
                    raise FullDataBackupError(
                        "legacy_query_audit_mismatch",
                        "legacy query provider recovery closure does not verify",
                    )
            else:
                if any(
                    member.get("scope") in _LEGACY_QUERY_SCOPES
                    for member in members
                ):
                    raise FullDataBackupError(
                        "legacy_query_manifest_missing",
                        "legacy query members require a closed recovery claim",
                    )
                legacy_query_audit = {
                    "schema": _LEGACY_QUERY_AUDIT_SCHEMA,
                    "status": "legacy_v3_not_included",
                    "registered_snapshot_count": 0,
                    "snapshots": [],
                    "closure_sha256": None,
                }
            artifact = _artifact_audit(bundle / MEMBERS_DIRECTORY)
            if artifact != manifest.get("artifact_closure"):
                raise FullDataBackupError("artifact_audit_mismatch", "artifact closure claim is stale")
            acquisition = self._acquisition_audit(bundle / MEMBERS_DIRECTORY)
            if acquisition != manifest.get("acquisition_closure"):
                raise FullDataBackupError("acquisition_audit_mismatch", "acquisition closure claim is stale")
            corpus_member = bundle / MEMBERS_DIRECTORY / "corpus" / CORPUS_DATABASE_NAME
            corpus_claims = _corpus_audit(corpus_member)
            if corpus_claims != manifest.get("corpus_recovery_claims"):
                raise FullDataBackupError("corpus_claims_mismatch", "corpus recovery claims do not verify")
            if _scope_summary(members) != manifest.get("scope_summary"):
                raise FullDataBackupError("scope_summary_mismatch", "scope summary is invalid")
            methods: Dict[str, int] = {}
            for member in members:
                method = str(member["copy_method"])
                methods[method] = methods.get(method, 0) + 1
            expected_copy_summary = {
                "methods": {key: methods[key] for key in sorted(methods)},
                "logical_bytes": sum(int(member["byte_length"]) for member in members),
                "allocated_bytes_reported": sum(
                    int(member["allocated_bytes"]) for member in members
                ),
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
            }
            if manifest.get("copy_summary") != expected_copy_summary:
                raise FullDataBackupError("copy_summary_mismatch", "copy summary is invalid")
            expected_private_protection = (
                "encrypted_members_only"
                if any(member["scope"] == "encrypted_private_annotation" for member in members)
                else "not_present"
            )
            legacy_protection = {
                "bundle": "owner_selected_local_copy",
                "private_annotations": expected_private_protection,
                "secrets": "excluded_fail_closed",
            }
            application_protection = {
                "bundle": "plaintext-owner-selected-copy",
                "contains_private_data": True,
                "application_state": "plaintext_owner_selected_snapshots",
                "private_annotations": expected_private_protection,
                "secrets": "excluded_fail_closed",
            }
            expected_protection = (
                application_protection
                if application_audit["status"] == "included"
                else legacy_protection
            )
            if manifest.get("protection") != expected_protection:
                raise FullDataBackupError("protection_claim_invalid", "bundle protection claim is invalid")
            capacity = manifest.get("capacity")
            capacity_v1_fields = {
                "schema",
                "logical_bytes_estimate",
                "source_allocated_bytes_reported",
                "free_bytes_before",
                "reserve_bytes",
                "working_headroom_bytes",
                "required_free_bytes",
                "accounting_basis",
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership",
            }
            capacity_v2_fields = capacity_v1_fields | {
                "logical_size_ceiling_bytes",
                "absolute_supported_ceiling_bytes",
                "logical_size_policy",
                "logical_size_within_ceiling",
                "live_free_space_sufficient",
                "rejection_reason",
                "ok",
                "free_space_measured_independently_from_logical_ceiling",
                "untouched_reserve_bytes",
            }
            capacity_v3_fields = capacity_v2_fields | {
                "volume_total_bytes",
                "immediately_free_bytes",
                "important_usage_available_bytes",
                "estimated_reclaimable_bytes",
                "important_usage_measurement",
                "effective_untouched_reserve_bytes",
                "reserve_guard_bytes",
                "build_peak_bytes",
                "active_reserved_peak_bytes_before",
                "active_reserved_peak_bytes_after",
                "available_for_start_bytes",
                "capacity_basis",
                "immediate_reserve_sufficient",
                "reservation_receipt_sha256",
                "reservation_receipt",
                "measured_at",
                "expires_at",
                "shared_reservation_recorded",
                "reservation_receipt_authority_scope",
            }
            if not isinstance(capacity, Mapping) or (
                capacity.get("schema")
                == "hapa.language.full-data-capacity-receipt.v1"
                and set(capacity) != capacity_v1_fields
            ) or (
                capacity.get("schema")
                == "hapa.language.full-data-capacity-receipt.v2"
                and set(capacity) != capacity_v2_fields
            ) or (
                capacity.get("schema")
                == "hapa.language.full-data-capacity-receipt.v3"
                and set(capacity) != capacity_v3_fields
            ) or capacity.get("schema") not in {
                "hapa.language.full-data-capacity-receipt.v1",
                "hapa.language.full-data-capacity-receipt.v2",
                "hapa.language.full-data-capacity-receipt.v3",
            }:
                raise FullDataBackupError("capacity_claim_invalid", "capacity receipt fields are invalid")
            integer_fields = [
                "logical_bytes_estimate",
                "source_allocated_bytes_reported",
                "free_bytes_before",
                "reserve_bytes",
                "working_headroom_bytes",
                "required_free_bytes",
            ]
            if capacity.get("schema") in {
                "hapa.language.full-data-capacity-receipt.v2",
                "hapa.language.full-data-capacity-receipt.v3",
            }:
                integer_fields.extend(
                    [
                        "logical_size_ceiling_bytes",
                        "absolute_supported_ceiling_bytes",
                        "untouched_reserve_bytes",
                    ]
                )
            if capacity.get("schema") == "hapa.language.full-data-capacity-receipt.v3":
                integer_fields.extend(
                    [
                        "volume_total_bytes",
                        "immediately_free_bytes",
                        "effective_untouched_reserve_bytes",
                        "reserve_guard_bytes",
                        "build_peak_bytes",
                        "active_reserved_peak_bytes_before",
                        "active_reserved_peak_bytes_after",
                        "available_for_start_bytes",
                    ]
                )
            for field in integer_fields:
                if isinstance(capacity.get(field), bool) or not isinstance(capacity.get(field), int) or capacity[field] < 0:
                    raise FullDataBackupError("capacity_claim_invalid", "capacity receipt value is invalid")
            if capacity.get(
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership"
            ) is not True:
                raise FullDataBackupError("capacity_claim_invalid", "capacity receipt is internally inconsistent")
            if capacity.get("schema") in {
                "hapa.language.full-data-capacity-receipt.v1",
                "hapa.language.full-data-capacity-receipt.v2",
            } and (
                capacity.get("required_free_bytes")
                != capacity.get("reserve_bytes")
                + capacity.get("working_headroom_bytes")
                or capacity.get("free_bytes_before")
                < capacity.get("required_free_bytes")
                or capacity.get("accounting_basis")
                not in {
                    "apfs_clone_metadata_headroom_then_recheck_before_fallback",
                    "logical_byte_copy_or_sqlite_snapshot",
                }
            ):
                raise FullDataBackupError(
                    "capacity_claim_invalid",
                    "legacy capacity receipt is internally inconsistent",
                )
            if capacity.get("schema") in {
                "hapa.language.full-data-capacity-receipt.v2",
                "hapa.language.full-data-capacity-receipt.v3",
            } and (
                capacity.get("absolute_supported_ceiling_bytes")
                != ABSOLUTE_MAX_LOGICAL_BYTES
                or not 0 < capacity.get("logical_size_ceiling_bytes", 0)
                <= ABSOLUTE_MAX_LOGICAL_BYTES
                or capacity.get("logical_bytes_estimate")
                > capacity.get("logical_size_ceiling_bytes")
                or capacity.get("logical_size_policy")
                != "explicit_large_foundation_ceiling"
                or capacity.get("logical_size_within_ceiling") is not True
                or capacity.get("live_free_space_sufficient") is not True
                or capacity.get("rejection_reason") is not None
                or capacity.get("ok") is not True
                or capacity.get("free_space_measured_independently_from_logical_ceiling")
                is not True
                or capacity.get("untouched_reserve_bytes")
                != capacity.get("reserve_bytes")
            ):
                raise FullDataBackupError(
                    "capacity_claim_invalid",
                    "large-foundation capacity receipt is internally inconsistent",
                )
            if capacity.get("schema") == "hapa.language.full-data-capacity-receipt.v3":
                important = capacity.get("important_usage_available_bytes")
                reclaimable = capacity.get("estimated_reclaimable_bytes")
                if important is not None and (
                    isinstance(important, bool)
                    or not isinstance(important, int)
                    or important < capacity["immediately_free_bytes"]
                ):
                    raise FullDataBackupError(
                        "capacity_claim_invalid",
                        "important-use capacity value is invalid",
                    )
                if reclaimable is not None and (
                    isinstance(reclaimable, bool)
                    or not isinstance(reclaimable, int)
                    or reclaimable < 0
                ):
                    raise FullDataBackupError(
                        "capacity_claim_invalid",
                        "reclaimable capacity value is invalid",
                    )
                expected_available = max(
                    capacity["immediately_free_bytes"], int(important or 0)
                )
                expected_reclaimable = (
                    None
                    if important is None
                    else important - capacity["immediately_free_bytes"]
                )
                if (
                    capacity.get("free_bytes_before")
                    != capacity.get("immediately_free_bytes")
                    or capacity.get("build_peak_bytes")
                    != capacity.get("logical_bytes_estimate")
                    or capacity.get("working_headroom_bytes")
                    != capacity.get("build_peak_bytes")
                    or capacity.get("active_reserved_peak_bytes_after")
                    != capacity.get("active_reserved_peak_bytes_before")
                    + capacity.get("build_peak_bytes")
                    or capacity.get("effective_untouched_reserve_bytes")
                    < capacity.get("untouched_reserve_bytes")
                    or capacity.get("reserve_guard_bytes")
                    != _reserve_guard(
                        capacity.get("effective_untouched_reserve_bytes")
                    )
                    or capacity.get("required_free_bytes")
                    != capacity.get("active_reserved_peak_bytes_after")
                    + capacity.get("effective_untouched_reserve_bytes")
                    + capacity.get("reserve_guard_bytes")
                    or capacity.get("available_for_start_bytes")
                    != expected_available
                    or capacity.get("immediately_free_bytes")
                    < capacity.get("effective_untouched_reserve_bytes")
                    + capacity.get("reserve_guard_bytes")
                    or expected_available < capacity.get("required_free_bytes")
                    or reclaimable != expected_reclaimable
                    or capacity.get("capacity_basis")
                    != (
                        "macos_important_usage_with_immediate_reserve"
                        if important is not None
                        else "immediately_free_conservative_fallback"
                    )
                    or capacity.get("immediate_reserve_sufficient") is not True
                    or capacity.get("accounting_basis")
                    != "logical_byte_copy_worst_case_shared_reservation"
                    or not isinstance(
                        capacity.get("important_usage_measurement"), Mapping
                    )
                    or not isinstance(capacity.get("measured_at"), str)
                    or not str(capacity.get("measured_at")).endswith("Z")
                    or not isinstance(capacity.get("expires_at"), str)
                    or not str(capacity.get("expires_at")).endswith("Z")
                    or not isinstance(
                        capacity.get("reservation_receipt_sha256"), str
                    )
                    or _DIGEST_RE.fullmatch(
                        str(capacity.get("reservation_receipt_sha256"))
                    )
                    is None
                    or capacity.get("shared_reservation_recorded") is not True
                    or capacity.get("reservation_receipt_authority_scope")
                    != EMBEDDED_CAPACITY_AUTHORITY_SCOPE
                ):
                    raise FullDataBackupError(
                        "capacity_claim_invalid",
                        "shared reservation capacity receipt is internally inconsistent",
                    )
                try:
                    bound_reservation = validate_reservation_receipt_binding(
                        capacity.get("reservation_receipt")
                    )
                except CapacityReservationError as exc:
                    raise _translate_capacity_error(
                        exc,
                        code="capacity_claim_invalid",
                        message="shared reservation receipt binding does not verify",
                    ) from exc
                if (
                    bound_reservation.get("receipt_sha256")
                    != capacity.get("reservation_receipt_sha256")
                    or bound_reservation.get("volume_total_bytes")
                    != capacity.get("volume_total_bytes")
                    or bound_reservation.get("immediately_free_bytes")
                    != capacity.get("immediately_free_bytes")
                    or bound_reservation.get("important_usage_available_bytes")
                    != capacity.get("important_usage_available_bytes")
                    or bound_reservation.get("estimated_reclaimable_bytes")
                    != capacity.get("estimated_reclaimable_bytes")
                    or bound_reservation.get("build_peak_bytes")
                    != capacity.get("build_peak_bytes")
                    or bound_reservation.get("untouched_reserve_bytes")
                    != capacity.get("untouched_reserve_bytes")
                    or bound_reservation.get("measured_at")
                    != capacity.get("measured_at")
                    or bound_reservation.get("expires_at")
                    != capacity.get("expires_at")
                ):
                    raise FullDataBackupError(
                        "capacity_claim_invalid",
                        "capacity projection differs from its bound admission receipt",
                    )
            if manifest.get("compatibility") != {
                "lighter_v2_format": BACKUP_FORMAT,
                "v2_verification_and_restore_unchanged": True,
                "v2_is_not_full_data": True,
            }:
                raise FullDataBackupError("compatibility_claim_invalid", "v2 compatibility claim is invalid")
            legacy_excluded = [
                "bootstrap secrets",
                "bearer tokens",
                "identity private keys",
                "sessions",
                "mutable acquisition source cache",
                "in-progress acquisition staging",
                "unencrypted private annotations",
            ]
            current_excluded = [
                "bootstrap secrets",
                "bearer tokens",
                "identity private keys",
                "sessions",
                "mutable acquisition source cache",
                "unregistered current-refresh snapshots and objects",
                "current-refresh partials, locks, quarantine, and staging",
                "in-progress acquisition staging",
                "unencrypted private annotations",
            ]
            expected_excluded = list(
                current_excluded
                if "current_refresh_closure" in manifest
                else legacy_excluded
            )
            if "legacy_query_closure" in manifest:
                expected_excluded.insert(
                    expected_excluded.index("in-progress acquisition staging"),
                    "unregistered legacy query providers and query staging",
                )
            if manifest.get("excluded") != expected_excluded:
                raise FullDataBackupError("exclusion_claim_invalid", "backup exclusions are invalid")
            storage = manifest.get("storage")
            if not isinstance(storage, Mapping):
                raise FullDataBackupError("storage_truth_invalid", "storage truth is absent")
            if set(storage) != {
                "truth",
                "same_device",
                "distinct_device_observed",
                "operator_attested_independent_storage",
                "independent_storage",
                "apfs_clone_is_same_device_cow_not_independent",
            }:
                raise FullDataBackupError("storage_truth_invalid", "storage truth fields are inexact")
            if storage.get("truth") not in {
                "same_device_copy_not_device_loss_protection",
                "independent_storage_operator_attested_distinct_device_observed",
                "distinct_device_observed_independence_not_attested",
            }:
                raise FullDataBackupError("storage_truth_invalid", "storage truth label is invalid")
            if storage.get("truth") == "same_device_copy_not_device_loss_protection" and (
                storage.get("same_device") is not True
                or storage.get("distinct_device_observed") is not False
                or storage.get("independent_storage") is not False
            ):
                raise FullDataBackupError("storage_truth_invalid", "same-device truth facts conflict")
            if storage.get("truth") == "independent_storage_operator_attested_distinct_device_observed" and (
                storage.get("same_device") is not False
                or storage.get("distinct_device_observed") is not True
                or storage.get("operator_attested_independent_storage") is not True
                or storage.get("independent_storage") is not True
            ):
                raise FullDataBackupError("storage_truth_invalid", "independent-storage truth facts conflict")
            if storage.get("truth") == "distinct_device_observed_independence_not_attested" and (
                storage.get("same_device") is not False
                or storage.get("distinct_device_observed") is not True
                or storage.get("operator_attested_independent_storage") is not False
                or storage.get("independent_storage") is not False
            ):
                raise FullDataBackupError("storage_truth_invalid", "distinct-device truth facts conflict")
            has_clone = any(member["copy_method"] == "apfs_clone" for member in members)
            if has_clone and (
                storage.get("same_device") is not True
                or storage.get("independent_storage") is not False
                or storage.get("distinct_device_observed") is not False
                or storage.get("apfs_clone_is_same_device_cow_not_independent") is not True
            ):
                raise FullDataBackupError("clone_truth_invalid", "APFS clone storage truth is invalid")
            return {
                "ok": True,
                "path": str(bundle),
                "manifest_digest": manifest_digest,
                "manifest": manifest,
                "corpus_recovery_claims": corpus_claims,
                "application_recovery_audit": application_audit,
                "opportunity_index_audit": opportunity_index_audit,
                "data_foundation_job_audit": data_foundation_job_audit,
                "current_refresh_audit": current_refresh_audit,
                "legacy_query_audit": legacy_query_audit,
                "capacity_verification_authority": capacity.get(
                    "reservation_receipt_authority_scope"
                ),
                "errors": [],
            }
        except (OSError, UnicodeError, FullDataBackupError) as exc:
            if (
                progress is not None
                and isinstance(exc, FullDataBackupError)
                and exc.code.startswith("capacity_")
            ):
                raise
            code = exc.code if isinstance(exc, FullDataBackupError) else "backup_unreadable"
            errors.append({"error": code})
            return {"ok": False, "path": str(bundle), "errors": errors}

    verify_backup = verify

    @staticmethod
    def _copy_verified_member(
        source: Path,
        destination: Path,
        member: Mapping[str, Any],
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> None:
        FullDataBackupManager._copy_bytes(
            source,
            destination,
            str(member["sha256"]),
            int(member["byte_length"]),
            progress=progress,
        )

    @staticmethod
    def _restored_target_matches(
        target: Path, members: Sequence[Mapping[str, Any]]
    ) -> bool:
        """Prove that an installed restore is the exact manifest closure."""

        try:
            actual = {
                path.relative_to(target).as_posix(): path
                for path in _walk_regular(target)
            }
        except FullDataBackupError:
            return False
        expected = {str(member["path"]): member for member in members}
        if set(actual) != set(expected):
            return False
        for path, member in expected.items():
            try:
                digest, length, _allocated = _hash_file(actual[path])
            except FullDataBackupError:
                return False
            if (
                digest != member.get("sha256")
                or length != member.get("byte_length")
            ):
                return False
        return True

    def restore(
        self,
        backup_path: Union[str, Path],
        target_root: Optional[Union[str, Path]] = None,
        *,
        offline: bool,
        replace: bool = False,
    ) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        if _inside(self.capacity_control_root, bundle) or _inside(
            bundle, self.capacity_control_root
        ):
            raise FullDataBackupError(
                "capacity_control_restore_bundle_overlap",
                "capacity coordination and restore bundle must be disjoint",
            )
        if self._format(bundle) == BACKUP_FORMAT:
            selected = self.state_root if target_root is None else Path(target_root).expanduser().absolute()
            if selected != self.state_root:
                raise FullDataBackupError("legacy_target_unsupported", "v2 restore targets its configured state root")
            if not offline:
                raise FullDataBackupError("offline_restore_required", "restore requires explicit offline custody")
            raise FullDataBackupError(
                "legacy_restore_capacity_uncoordinated",
                "legacy v2 restore predates device reservations; migrate to a verified v3 full-data bundle",
            )
        if not offline:
            raise FullDataBackupError("offline_restore_required", "full-data restore requires explicit offline custody")
        verification = self.verify(bundle)
        if verification.get("ok") is not True:
            raise FullDataBackupError("backup_verification_failed", "full-data backup verification failed")
        manifest = verification["manifest"]
        target = (
            self.state_root
            if target_root is None
            else Path(target_root).expanduser().absolute()
        )
        parent = target.parent
        _real_directory(parent, create=True)
        if _inside(self.capacity_control_root, target) or _inside(
            target, self.capacity_control_root
        ):
            raise FullDataBackupError(
                "capacity_control_restore_overlap",
                "capacity coordination and restore target must be disjoint",
            )
        if _inside(bundle, target) or _inside(target, bundle):
            raise FullDataBackupError("restore_path_overlap", "backup and restore paths cannot overlap")

        def cleanup_state(
            error: Optional[BaseException] = None,
            *,
            retained: Optional[Mapping[str, Any]] = None,
            retained_marker_identity: Optional[Tuple[int, int]] = None,
            retained_tree_identity: Optional[Tuple[int, int]] = None,
            installed_target_identity: Optional[Tuple[int, int]] = None,
        ) -> Dict[str, Any]:
            marker_receipt = retained_marker_receipt(
                retained_marker_identity
            )
            tree_receipt: Optional[Dict[str, Any]] = None
            if retained is not None:
                tree_receipt = dict(retained)
                expected_tree_identity = (
                    int(retained["device"]),
                    int(retained["inode"]),
                )
                fresh_tree = uncertain_tree_evidence(
                    "displaced_target",
                    displaced,
                    expected_tree_identity,
                    error,
                )
                tree_receipt.update(fresh_tree)
            elif retained_tree_identity is not None:
                tree_receipt = uncertain_tree_evidence(
                    "displaced_target",
                    displaced,
                    retained_tree_identity,
                    error,
                )

            target_receipt = (
                None
                if installed_target_identity is None
                else target_custody_evidence(installed_target_identity)
            )
            target_bound = bool(
                target_receipt is None
                or target_receipt.get("canonical_binding") is True
            )

            complete = (
                error is None
                and retained is None
                and retained_tree_identity is None
                and marker_receipt is None
                and target_bound
            )
            if complete:
                return {
                    "status": "complete",
                    "code": None,
                    "cause_code": None,
                    "path": None,
                    "marker_path": None,
                    "marker_canonical_path": None,
                    "identity_bound": target_receipt is not None,
                    "retry_safe": True,
                    "retry_permitted": True,
                    "retry_mode": "normal",
                    "automatic_cleanup": None,
                    "automatic_retry_deletes": None,
                    "manual_operator_action_required": False,
                    "retained_tree": None,
                    "retained_marker": None,
                    "target": target_receipt,
                }

            tree_bound = bool(
                tree_receipt is None
                or (
                    tree_receipt.get("canonical_binding") is True
                    and tree_receipt.get("path") is not None
                    and tree_receipt.get("measurement_error") is None
                )
            )
            marker_bound = bool(
                marker_receipt is None
                or marker_receipt.get("canonical_binding") is True
            )
            exactly_bound = tree_bound and marker_bound and target_bound
            clean_retention = error is None and exactly_bound
            if retained is not None and clean_retention:
                status = "committed_with_retained_rollback"
                code = "restore_displaced_retained_manual_cleanup_required"
            elif tree_receipt is None and clean_retention:
                status = "committed_with_retained_marker"
                code = "restore_commit_marker_retained_manual_cleanup_required"
            elif not target_bound:
                status = "committed_with_cleanup_debt"
                code = "restore_installed_target_identity_drift"
            else:
                status = "committed_with_cleanup_debt"
                code = "restore_displaced_cleanup_failed"
            return {
                "status": status,
                "code": code,
                "cause_code": (
                    "restore_installed_target_identity_drift"
                    if error is None and not target_bound
                    else None if error is None else _failure_code(error)
                ),
                "path": (
                    None if tree_receipt is None else tree_receipt.get("path")
                ),
                "marker_path": (
                    None
                    if marker_receipt is None
                    else marker_receipt.get("path")
                ),
                "marker_canonical_path": (
                    None
                    if marker_receipt is None
                    else marker_receipt.get("canonical_path")
                ),
                "identity_bound": exactly_bound,
                "retry_safe": clean_retention,
                "retry_permitted": clean_retention,
                "retry_mode": (
                    "idempotent_verification_only"
                    if clean_retention
                    else "manual_reconciliation_required"
                ),
                "automatic_cleanup": False,
                "automatic_retry_deletes": False,
                "manual_operator_action_required": True,
                "retained_tree": tree_receipt,
                "retained_marker": marker_receipt,
                "target": target_receipt,
            }

        def committed_result(
            *,
            claims: Mapping[str, Any],
            application: Mapping[str, Any],
            opportunity_index: Mapping[str, Any],
            jobs: Mapping[str, Any],
            current_refresh: Mapping[str, Any],
            legacy_query: Mapping[str, Any],
            cleanup: Mapping[str, Any],
            idempotent: bool,
        ) -> Dict[str, Any]:
            cleanup_value = dict(cleanup)
            target_receipt = cleanup_value.get("target")
            canonical_target_bound = not (
                isinstance(target_receipt, Mapping)
                and target_receipt.get("canonical_binding") is not True
            )
            return {
                "ok": True,
                "committed": True,
                "idempotent": idempotent,
                "cleanup": cleanup_value,
                "path": str(target) if canonical_target_bound else None,
                "backup_id": manifest["backup_id"],
                "manifest_digest": verification["manifest_digest"],
                "offline": True,
                "replaced": replace,
                "member_count": len(manifest["members"]),
                "corpus_recovery_claims": dict(claims),
                "application_recovery_audit": dict(application),
                "opportunity_index_audit": dict(opportunity_index),
                "data_foundation_job_audit": dict(jobs),
                "current_refresh_audit": dict(current_refresh),
                "legacy_query_audit": dict(legacy_query),
                "empty_planes": [
                    name
                    for name, value in sorted(claims["planes"].items())
                    if value["empty"]
                ],
            }

        restore_identity = hashlib.sha256(
            str(target).encode("utf-8")
        ).hexdigest()
        displaced = parent / (".full-data-restore-displaced-" + restore_identity)
        debt_marker = parent / (
            ".full-data-restore-debt-" + restore_identity + ".json"
        )
        rollback_install = parent / (
            ".full-data-restore-uncommitted-install-" + restore_identity
        )

        def retained_name_is_closed(role: Any, name: Any) -> bool:
            if (
                not isinstance(role, str)
                or not isinstance(name, str)
                or not name
                or name in {".", ".."}
                or Path(name).name != name
            ):
                return False
            if role == "displaced_target":
                return name == displaced.name
            if role == "uncommitted_install":
                return name == rollback_install.name
            if role == "failed_install":
                return name.startswith(".full-data-restore-failed-install-")
            if role == "failed_install_at_target":
                return name == target.name
            if role == "staged_restore":
                return name.startswith(".full-data-restore-stage-")
            return False

        def marker_value(
            state: str,
            displaced_identity: Optional[Tuple[int, int]],
            installed_identity: Optional[Tuple[int, int]],
            *,
            recovery_code: Optional[str] = None,
            target_semantics: str = "transition_pending",
            retained_trees: Sequence[Mapping[str, Any]] = (),
        ) -> Dict[str, Any]:
            if state in {"committed_retained", "committed_no_rollback"}:
                retry_permitted = True
                retry_mode = "idempotent_verification_only"
            elif recovery_code is not None:
                retry_permitted = False
                retry_mode = "manual_reconciliation_required"
            else:
                retry_permitted = True
                retry_mode = "normal"
            basis = {
                "schema": RESTORE_DEBT_SCHEMA,
                "state": state,
                "target_sha256": restore_identity,
                "backup_id": manifest["backup_id"],
                "manifest_digest": verification["manifest_digest"],
                "displaced_name": displaced.name,
                "displaced_identity": (
                    None
                    if displaced_identity is None
                    else list(displaced_identity)
                ),
                "installed_identity": (
                    None
                    if installed_identity is None
                    else list(installed_identity)
                ),
                "recovery_code": recovery_code,
                "target_semantics": target_semantics,
                "manual_operator_action_required": recovery_code is not None,
                "automatic_cleanup": False,
                "retry_permitted": retry_permitted,
                "retry_mode": retry_mode,
                "retained_trees": [dict(item) for item in retained_trees],
            }
            return {**basis, "marker_sha256": _sha256_json(basis)}

        def retained_tree_record(
            role: str,
            path: Path,
            identity: Tuple[int, int],
        ) -> Dict[str, Any]:
            return _retained_tree_identity_receipt(
                path,
                expected_identity=identity,
                role=role,
            )

        def retained_marker_receipt(
            marker_identity: Optional[Tuple[int, int]],
        ) -> Optional[Dict[str, Any]]:
            if marker_identity is None:
                return None
            observed_identity: Optional[Tuple[int, int]] = None
            details: Optional[os.stat_result] = None
            try:
                candidate = debt_marker.lstat()
                if not stat.S_ISLNK(candidate.st_mode) and stat.S_ISREG(
                    candidate.st_mode
                ):
                    details = candidate
                    observed_identity = (
                        int(candidate.st_dev),
                        int(candidate.st_ino),
                    )
            except OSError:
                pass
            canonical_binding = observed_identity == marker_identity
            return {
                "path": str(debt_marker) if canonical_binding else None,
                "canonical_path": str(debt_marker),
                "canonical_binding": canonical_binding,
                "custody": (
                    "canonical_name_identity_bound"
                    if canonical_binding
                    else "name_detached_or_replaced_location_unknown"
                ),
                "device": marker_identity[0],
                "inode": marker_identity[1],
                "observed_canonical_identity": (
                    None
                    if observed_identity is None
                    else list(observed_identity)
                ),
                "byte_length": (
                    int(details.st_size) if canonical_binding and details else None
                ),
                "allocated_bytes": (
                    _allocated_bytes(details)
                    if canonical_binding and details
                    else None
                ),
                "automatic_deletion": False,
                "automatic_cleanup": False,
                "manual_operator_action_required": True,
            }

        def untrusted_marker_receipt(
            expected_identity: Optional[Tuple[int, int]],
        ) -> Dict[str, Any]:
            observed_identity: Optional[Tuple[int, int]] = None
            observed_bytes: Optional[int] = None
            try:
                details = debt_marker.lstat()
                if not stat.S_ISLNK(details.st_mode) and stat.S_ISREG(
                    details.st_mode
                ):
                    observed_identity = (
                        int(details.st_dev),
                        int(details.st_ino),
                    )
                    observed_bytes = int(details.st_size)
            except OSError:
                pass
            return {
                "path": None,
                "canonical_path": str(debt_marker),
                "canonical_binding": False,
                "custody": "canonical_marker_unverified_no_action_path",
                "device": (
                    None if expected_identity is None else expected_identity[0]
                ),
                "inode": (
                    None if expected_identity is None else expected_identity[1]
                ),
                "observed_canonical_identity": (
                    None
                    if observed_identity is None
                    else list(observed_identity)
                ),
                "byte_length": None,
                "allocated_bytes": None,
                "observed_canonical_byte_length": observed_bytes,
                "automatic_deletion": False,
                "automatic_cleanup": False,
                "manual_operator_action_required": True,
            }

        def target_custody_evidence(
            expected_identity: Optional[Tuple[int, int]],
        ) -> Dict[str, Any]:
            observed_identity: Optional[Tuple[int, int]] = None
            observed_kind = "missing"
            try:
                details = target.lstat()
                observed_identity = (
                    int(details.st_dev),
                    int(details.st_ino),
                )
                if stat.S_ISLNK(details.st_mode):
                    observed_kind = "symlink"
                elif stat.S_ISDIR(details.st_mode):
                    observed_kind = "directory"
                else:
                    observed_kind = "non_directory"
            except OSError:
                pass
            canonical_binding = (
                expected_identity is not None
                and observed_kind == "directory"
                and observed_identity == expected_identity
            )
            return {
                "path": str(target) if canonical_binding else None,
                "canonical_path": str(target),
                "canonical_binding": canonical_binding,
                "custody": (
                    "canonical_name_identity_bound"
                    if canonical_binding
                    else "target_missing_replaced_or_unbound_no_action_path"
                ),
                "expected_identity": (
                    None
                    if expected_identity is None
                    else list(expected_identity)
                ),
                "observed_identity": (
                    None
                    if observed_identity is None
                    else list(observed_identity)
                ),
                "observed_kind": observed_kind,
                "automatic_cleanup": False,
                "manual_operator_action_required": True,
            }

        def expected_target_identity(
            marker: Mapping[str, Any],
        ) -> Optional[Tuple[int, int]]:
            displaced_value = marker.get("displaced_identity")
            installed_value = marker.get("installed_identity")
            semantics = marker.get("target_semantics")
            if semantics in {
                "original_target_restored",
                "original_target_unchanged",
                "target_not_modified_by_restore",
            }:
                selected = displaced_value
            elif semantics in {
                "installed_target_verified",
                "uncommitted_install_retained_at_target",
            }:
                selected = installed_value
            elif marker.get("state") in {
                "installed",
                "committed",
                "committed_retained",
                "committed_no_rollback",
            }:
                selected = installed_value
            else:
                selected = displaced_value
            if not isinstance(selected, list) or len(selected) != 2:
                return None
            return tuple(int(value) for value in selected)

        def tree_record_evidence(
            item: Mapping[str, Any],
        ) -> Dict[str, Any]:
            result = dict(item)
            expected = tuple(int(value) for value in item["identity"])
            retained_path = parent / str(item["name"])
            observed_identity: Optional[Tuple[int, int]] = None
            observed_kind = "missing"
            try:
                details = retained_path.lstat()
                observed_identity = (
                    int(details.st_dev),
                    int(details.st_ino),
                )
                if stat.S_ISLNK(details.st_mode):
                    observed_kind = "symlink"
                elif stat.S_ISDIR(details.st_mode):
                    observed_kind = "directory"
                else:
                    observed_kind = "non_directory"
            except OSError:
                pass
            canonical_binding = (
                observed_kind == "directory" and observed_identity == expected
            )
            storage: Optional[Mapping[str, Any]] = None
            measurement_error: Optional[str] = None
            if canonical_binding:
                try:
                    storage = _retained_tree_storage_receipt(
                        retained_path,
                        expected_identity=expected,
                    )
                except Exception as measurement:
                    measurement_error = _failure_code(measurement)
                    try:
                        after = retained_path.lstat()
                        observed_identity = (
                            int(after.st_dev),
                            int(after.st_ino),
                        )
                        if stat.S_ISLNK(after.st_mode):
                            observed_kind = "symlink"
                        elif stat.S_ISDIR(after.st_mode):
                            observed_kind = "directory"
                        else:
                            observed_kind = "non_directory"
                    except OSError:
                        observed_identity = None
                        observed_kind = "missing"
                    canonical_binding = (
                        observed_kind == "directory"
                        and observed_identity == expected
                    )
            else:
                measurement_error = "restore_cleanup_debt_identity_drift"
            actionable = canonical_binding and storage is not None
            result.update(
                {
                    "device": expected[0],
                    "inode": expected[1],
                    "path": (
                        str(retained_path) if actionable else None
                    ),
                    "canonical_path": str(retained_path),
                    "canonical_binding": canonical_binding,
                    "custody": (
                        "canonical_name_identity_bound"
                        if canonical_binding
                        else "name_detached_or_replaced_location_unknown"
                    ),
                    "observed_canonical_identity": (
                        None
                        if observed_identity is None
                        else list(observed_identity)
                    ),
                    "observed_kind": observed_kind,
                    "entry_count": (
                        None if storage is None else storage["entry_count"]
                    ),
                    "apparent_bytes": (
                        None if storage is None else storage["apparent_bytes"]
                    ),
                    "allocated_bytes": (
                        None if storage is None else storage["allocated_bytes"]
                    ),
                    "measurement": (
                        None if storage is None else storage["measurement"]
                    ),
                    "measurement_error": measurement_error,
                    "automatic_cleanup": False,
                }
            )
            return result

        def uncertain_tree_evidence(
            role: str,
            retained_path: Path,
            expected_identity: Optional[Tuple[int, int]],
            error: Optional[BaseException],
        ) -> Dict[str, Any]:
            observed_identity: Optional[Tuple[int, int]] = None
            observed_kind = "missing"
            try:
                details = retained_path.lstat()
                observed_identity = (
                    int(details.st_dev),
                    int(details.st_ino),
                )
                if stat.S_ISLNK(details.st_mode):
                    observed_kind = "symlink"
                elif stat.S_ISDIR(details.st_mode):
                    observed_kind = "directory"
                else:
                    observed_kind = "non_directory"
            except OSError:
                pass
            canonical_binding = (
                expected_identity is not None
                and observed_kind == "directory"
                and observed_identity == expected_identity
            )
            storage: Optional[Mapping[str, Any]] = None
            measurement_error: Optional[str] = None
            if canonical_binding:
                try:
                    storage = _retained_tree_storage_receipt(
                        retained_path,
                        expected_identity=expected_identity,
                    )
                except Exception as measurement:
                    measurement_error = _failure_code(measurement)
                    try:
                        after = retained_path.lstat()
                        observed_identity = (
                            int(after.st_dev),
                            int(after.st_ino),
                        )
                        if stat.S_ISLNK(after.st_mode):
                            observed_kind = "symlink"
                        elif stat.S_ISDIR(after.st_mode):
                            observed_kind = "directory"
                        else:
                            observed_kind = "non_directory"
                    except OSError:
                        observed_identity = None
                        observed_kind = "missing"
                    canonical_binding = (
                        observed_kind == "directory"
                        and observed_identity == expected_identity
                    )
            else:
                measurement_error = (
                    "restore_cleanup_debt_unbound_name"
                    if expected_identity is None
                    else "restore_cleanup_debt_identity_drift"
                )
            return {
                "role": role,
                "name": retained_path.name,
                "path": (
                    str(retained_path)
                    if canonical_binding and storage is not None
                    else None
                ),
                "canonical_path": str(retained_path),
                "canonical_binding": canonical_binding,
                "custody": (
                    "canonical_name_identity_bound"
                    if canonical_binding
                    else "name_detached_or_replaced_location_unknown"
                ),
                "device": (
                    None if expected_identity is None else expected_identity[0]
                ),
                "inode": (
                    None if expected_identity is None else expected_identity[1]
                ),
                "identity": (
                    None if expected_identity is None else list(expected_identity)
                ),
                "observed_canonical_identity": (
                    None
                    if observed_identity is None
                    else list(observed_identity)
                ),
                "observed_kind": observed_kind,
                "entry_count": (
                    None if storage is None else storage["entry_count"]
                ),
                "apparent_bytes": (
                    None if storage is None else storage["apparent_bytes"]
                ),
                "allocated_bytes": (
                    None if storage is None else storage["allocated_bytes"]
                ),
                "measurement": (
                    None if storage is None else storage["measurement"]
                ),
                "measurement_error": measurement_error,
                "transition_cause_code": (
                    None if error is None else _failure_code(error)
                ),
                "automatic_deletion": False,
                "automatic_cleanup": False,
                "manual_operator_action_required": True,
            }

        def retention_evidence(
            code: str,
            target_semantics: str,
            trees: Sequence[Mapping[str, Any]],
            marker_identity: Optional[Tuple[int, int]] = None,
            target_identity: Optional[Tuple[int, int]] = None,
        ) -> Dict[str, Any]:
            marker_receipt = retained_marker_receipt(marker_identity)
            if marker_identity is None and (
                debt_marker.exists() or debt_marker.is_symlink()
            ):
                marker_receipt = untrusted_marker_receipt(None)
            tree_receipts = [tree_record_evidence(item) for item in trees]
            target_receipt = target_custody_evidence(target_identity)
            identity_bound = (
                all(
                    item.get("canonical_binding") is True
                    for item in tree_receipts
                )
                and marker_identity is not None
                and marker_receipt is not None
                and marker_receipt.get("canonical_binding") is True
                and target_receipt.get("canonical_binding") is True
            )
            return {
                "status": "retained_manual_cleanup_required",
                "code": code,
                "marker_path": (
                    None
                    if marker_receipt is None
                    else marker_receipt.get("path")
                ),
                "marker_canonical_path": str(debt_marker),
                "target_semantics": target_semantics,
                "identity_bound": identity_bound,
                "retry_safe": False,
                "retry_permitted": False,
                "retry_mode": "manual_reconciliation_required",
                "automatic_cleanup": False,
                "automatic_retry_deletes": False,
                "manual_operator_action_required": True,
                "retained_trees": tree_receipts,
                "retained_marker": marker_receipt,
                "target": target_receipt,
            }

        def move_reached_expected_destination(error: BaseException) -> bool:
            return bool(
                getattr(error, "move_completed", False)
                and getattr(error, "move_destination_bound", False)
            )

        def set_cleanup_evidence(
            error: BaseException,
            evidence: Mapping[str, Any],
        ) -> Dict[str, Any]:
            combined = dict(evidence)
            move_evidence = getattr(error, "move_evidence", None)
            if isinstance(move_evidence, Mapping):
                combined["move_transition"] = dict(move_evidence)
                if move_evidence.get("destination_identity_bound") is not True:
                    combined["identity_bound"] = False
                    combined["target_semantics"] = (
                        "restore_move_completed_unexpected_identity_state_uncertain"
                    )
                elif move_evidence.get("parent_durability_confirmed") is not True:
                    combined["target_semantics"] = (
                        "restore_move_completed_expected_identity_"
                        "durability_uncertain"
                    )
            prior = getattr(error, "cleanup_evidence", None)
            if isinstance(prior, Mapping) and dict(prior) != combined:
                if "cleanup_failure" in prior:
                    combined["cleanup_failure"] = dict(
                        prior["cleanup_failure"]
                    )
                combined["prior_cleanup_evidence"] = dict(prior)
            try:
                error.cleanup_evidence = combined  # type: ignore[attr-defined]
            except (AttributeError, TypeError):
                pass
            return combined

        def set_target_drift_evidence(
            error: BaseException,
            *,
            expected_identity: Optional[Tuple[int, int]],
            target_semantics: str,
            marker_identity: Optional[Tuple[int, int]],
            trees: Sequence[Mapping[str, Any]] = (),
        ) -> Dict[str, Any]:
            evidence = retention_evidence(
                _failure_code(error),
                target_semantics,
                trees,
                marker_identity,
                expected_identity,
            )
            return set_cleanup_evidence(error, evidence)

        def set_recovery_state_evidence(
            error: BaseException,
            *,
            target_semantics: str,
            marker_identity: Tuple[int, int],
            expected_target: Optional[Tuple[int, int]],
            expected_displaced: Optional[Tuple[int, int]],
            expected_installed: Optional[Tuple[int, int]],
            marker_trees: Sequence[Mapping[str, Any]] = (),
            displaced_was_visible: bool = False,
            rollback_was_visible: bool = False,
        ) -> Dict[str, Any]:
            evidence = retention_evidence(
                _failure_code(error),
                target_semantics,
                marker_trees,
                marker_identity,
                expected_target,
            )
            trees = list(evidence["retained_trees"])
            recorded_names = {
                str(item.get("name"))
                for item in trees
                if isinstance(item.get("name"), str)
            }
            if displaced.name not in recorded_names and (
                displaced_was_visible
                or displaced.exists()
                or displaced.is_symlink()
            ):
                trees.append(
                    uncertain_tree_evidence(
                        "displaced_target",
                        displaced,
                        expected_displaced,
                        error,
                    )
                )
            if rollback_install.name not in recorded_names and (
                rollback_was_visible
                or rollback_install.exists()
                or rollback_install.is_symlink()
            ):
                trees.append(
                    uncertain_tree_evidence(
                        "uncommitted_install",
                        rollback_install,
                        expected_installed,
                        error,
                    )
                )
            evidence["retained_trees"] = trees
            evidence["identity_bound"] = bool(
                evidence["retained_marker"] is not None
                and evidence["retained_marker"].get("canonical_binding") is True
                and evidence["target"].get("canonical_binding") is True
                and all(
                    item.get("canonical_binding") is True for item in trees
                )
            )
            return set_cleanup_evidence(error, evidence)

        def set_validated_marker_evidence(
            error: BaseException,
            *,
            marker: Mapping[str, Any],
            marker_identity: Tuple[int, int],
            target_semantics: str,
        ) -> Dict[str, Any]:
            displaced_value = marker.get("displaced_identity")
            installed_value = marker.get("installed_identity")
            displaced_visible = displaced.exists() or displaced.is_symlink()
            rollback_visible = (
                rollback_install.exists() or rollback_install.is_symlink()
            )
            return set_recovery_state_evidence(
                error,
                target_semantics=target_semantics,
                marker_identity=marker_identity,
                expected_target=expected_target_identity(marker),
                expected_displaced=(
                    None
                    if displaced_value is None
                    else tuple(int(value) for value in displaced_value)
                ),
                expected_installed=(
                    None
                    if installed_value is None
                    else tuple(int(value) for value in installed_value)
                ),
                marker_trees=marker.get("retained_trees", []),
                displaced_was_visible=displaced_visible,
                rollback_was_visible=rollback_visible,
            )

        terminal_recovery_states = {
            "prepared_recovered_retained",
            "displaced_recovered_retained",
            "installed_rolled_back_retained",
            "prepared_conflict_retained",
            "install_failure_rolled_back_retained",
            "failure_rolled_back_retained",
            "failed_install_at_target_retained",
            "stage_failure_retained",
            "rollback_destination_conflict_retained",
        }

        def append_retention_marker(
            *,
            marker_identity: Tuple[int, int],
            state: str,
            code: str,
            target_semantics: str,
            displaced_identity: Optional[Tuple[int, int]],
            installed_identity: Optional[Tuple[int, int]],
            trees: Sequence[Mapping[str, Any]] = (),
            expected_target: Optional[Tuple[int, int]] = None,
        ) -> Dict[str, Any]:
            try:
                retained_marker_identity = _write_json_control(
                    debt_marker,
                    marker_value(
                        state,
                        displaced_identity,
                        installed_identity,
                        recovery_code=code,
                        target_semantics=target_semantics,
                        retained_trees=trees,
                    ),
                    replace_identity=marker_identity,
                )
            except BaseException as exc:
                try:
                    evidence = retention_evidence(
                        _failure_code(exc),
                        target_semantics,
                        trees,
                        marker_identity,
                        expected_target,
                    )
                    evidence["intended_recovery_code"] = code
                    exc.cleanup_evidence = evidence  # type: ignore[attr-defined]
                except (AttributeError, TypeError):
                    pass
                raise
            return retention_evidence(
                code,
                target_semantics,
                trees,
                retained_marker_identity,
                expected_target,
            )

        def append_retained_recovery(
            *,
            marker_identity: Tuple[int, int],
            state: str,
            code: str,
            target_semantics: str,
            displaced_identity: Optional[Tuple[int, int]],
            installed_identity: Optional[Tuple[int, int]],
            trees: Sequence[Mapping[str, Any]] = (),
            expected_target: Optional[Tuple[int, int]] = None,
            message: str,
        ) -> None:
            evidence = append_retention_marker(
                marker_identity=marker_identity,
                state=state,
                code=code,
                target_semantics=target_semantics,
                displaced_identity=displaced_identity,
                installed_identity=installed_identity,
                trees=trees,
                expected_target=expected_target,
            )
            error = FullDataBackupError(code, message)
            error.cleanup_evidence = evidence  # type: ignore[attr-defined]
            raise error

        def unverified_marker_error(
            error: FullDataBackupError,
            marker_identity: Optional[Tuple[int, int]],
        ) -> FullDataBackupError:
            evidence = retention_evidence(
                error.code,
                "restore_marker_unverified_state_unknown",
                [],
                None,
                None,
            )
            trees: List[Dict[str, Any]] = []
            for role, retained_path in (
                ("displaced_target", displaced),
                ("uncommitted_install", rollback_install),
            ):
                if retained_path.exists() or retained_path.is_symlink():
                    trees.append(
                        uncertain_tree_evidence(
                            role,
                            retained_path,
                            None,
                            error,
                        )
                    )
            evidence["retained_trees"] = trees
            evidence["retained_marker"] = untrusted_marker_receipt(
                marker_identity
            )
            evidence["marker_path"] = None
            evidence["identity_bound"] = False
            set_cleanup_evidence(error, evidence)
            return error

        def read_marker() -> Tuple[Dict[str, Any], Tuple[int, int]]:
            try:
                marker, marker_identity = _read_json_control(debt_marker)
            except FullDataBackupError as exc:
                marker_error: FullDataBackupError = exc
                if exc.code in {
                    "operation_marker_incomplete",
                    "operation_marker_invalid",
                    "operation_marker_oversize",
                }:
                    marker_error = FullDataBackupError(
                        "restore_cleanup_debt_marker_invalid",
                        "restore cleanup debt marker journal does not verify",
                    )
                expected_marker = getattr(exc, "marker_identity", None)
                if not (
                    isinstance(expected_marker, tuple)
                    and len(expected_marker) == 2
                ):
                    expected_marker = None
                unverified_marker_error(marker_error, expected_marker)
                if marker_error is exc:
                    raise
                raise marker_error from exc
            required_v1 = {
                "schema",
                "state",
                "target_sha256",
                "backup_id",
                "manifest_digest",
                "displaced_name",
                "displaced_identity",
                "installed_identity",
                "marker_sha256",
            }
            required_v2 = required_v1 | {
                "recovery_code",
                "target_semantics",
                "manual_operator_action_required",
                "automatic_cleanup",
                "retry_permitted",
                "retained_trees",
            }
            required_v3 = required_v2 | {"retry_mode"}
            basis = {
                key: value
                for key, value in marker.items()
                if key != "marker_sha256"
            }
            displaced_value = marker.get("displaced_identity")
            installed_value = marker.get("installed_identity")
            schema = marker.get("schema")
            fields_valid = (
                schema == RESTORE_DEBT_SCHEMA_V1 and set(marker) == required_v1
            ) or (
                schema == RESTORE_DEBT_SCHEMA_V2 and set(marker) == required_v2
            ) or (
                schema == RESTORE_DEBT_SCHEMA_V3 and set(marker) == required_v3
            )
            retained_trees = marker.get("retained_trees", [])
            marker_state = marker.get("state")
            state_is_string = isinstance(marker_state, str)
            closed_state = state_is_string and (
                marker_state
                in (terminal_recovery_states | {"committed_retained"})
                or (
                    marker_state == "committed_no_rollback"
                    and marker.get("recovery_code") is not None
                )
            )
            retained_trees_valid = (
                isinstance(retained_trees, list)
                and all(
                    isinstance(item, dict)
                    and set(item)
                    == {
                        "role",
                        "name",
                        "identity",
                        "entry_count",
                        "apparent_bytes",
                        "allocated_bytes",
                        "measurement",
                        "automatic_deletion",
                        "manual_operator_action_required",
                    }
                    and retained_name_is_closed(
                        item.get("role"), item.get("name")
                    )
                    and isinstance(item.get("identity"), list)
                    and len(item["identity"]) == 2
                    and all(
                        isinstance(value, int)
                        and not isinstance(value, bool)
                        and value >= 0
                        for value in item["identity"]
                    )
                    and isinstance(item.get("entry_count"), int)
                    and not isinstance(item["entry_count"], bool)
                    and item["entry_count"] >= 1
                    and isinstance(item.get("apparent_bytes"), int)
                    and not isinstance(item["apparent_bytes"], bool)
                    and item["apparent_bytes"] >= 0
                    and isinstance(item.get("allocated_bytes"), int)
                    and not isinstance(item["allocated_bytes"], bool)
                    and item["allocated_bytes"] >= 0
                    and item.get("measurement")
                    == "lstat_recursive_no_symlink_follow_stable_recheck"
                    and item.get("automatic_deletion") is False
                    and item.get("manual_operator_action_required") is True
                    for item in retained_trees
                )
            )
            if (
                not fields_valid
                or not state_is_string
                or marker_state
                not in {
                    "prepared",
                    "displaced",
                    "installed",
                    "committed",
                    "committed_retained",
                    "committed_no_rollback",
                    *terminal_recovery_states,
                }
                or (
                    marker.get("state") in {"prepared", "displaced"}
                    and installed_value is not None
                )
                or (
                    marker.get("state")
                    in {
                        "installed",
                        "committed",
                        "committed_retained",
                        "committed_no_rollback",
                    }
                    and installed_value is None
                )
                or (
                    marker.get("state")
                    in {
                        "prepared",
                        "displaced",
                        "installed",
                        "committed",
                        "committed_retained",
                        "committed_no_rollback",
                    }
                    and displaced_value is None
                )
                or marker.get("target_sha256") != restore_identity
                or marker.get("displaced_name") != displaced.name
                or (
                    displaced_value is not None
                    and (
                        not isinstance(displaced_value, list)
                        or len(displaced_value) != 2
                        or any(
                            isinstance(value, bool)
                            or not isinstance(value, int)
                            or value < 0
                            for value in displaced_value
                        )
                    )
                )
                or (
                    installed_value is not None
                    and (
                        not isinstance(installed_value, list)
                        or len(installed_value) != 2
                        or any(
                            isinstance(value, bool)
                            or not isinstance(value, int)
                            or value < 0
                            for value in installed_value
                        )
                    )
                )
                or marker.get("marker_sha256") != _sha256_json(basis)
                or not retained_trees_valid
                or (
                    schema == RESTORE_DEBT_SCHEMA_V1
                    and marker_state
                    not in {"prepared", "displaced", "installed", "committed"}
                )
                or (
                    schema == RESTORE_DEBT_SCHEMA_V2
                    and (
                        not isinstance(marker.get("target_semantics"), str)
                        or not marker["target_semantics"]
                        or marker.get("automatic_cleanup") is not False
                        or not isinstance(
                            marker.get("manual_operator_action_required"), bool
                        )
                        or not isinstance(marker.get("retry_permitted"), bool)
                        or (
                            marker.get("recovery_code") is not None
                            and (
                                not isinstance(marker["recovery_code"], str)
                                or not marker["recovery_code"]
                            )
                        )
                        or (
                            closed_state
                            and (
                                marker.get("recovery_code") is None
                                or marker.get(
                                    "manual_operator_action_required"
                                )
                                is not True
                                or marker.get("retry_permitted") is not False
                            )
                        )
                        or (
                            not closed_state
                            and marker_state != "committed_no_rollback"
                            and (
                                marker.get("recovery_code") is not None
                                or marker.get(
                                    "manual_operator_action_required"
                                )
                                is not False
                                or marker.get("retry_permitted") is not True
                                or retained_trees != []
                            )
                        )
                    )
                )
                or (
                    schema == RESTORE_DEBT_SCHEMA_V3
                    and (
                        not isinstance(marker.get("target_semantics"), str)
                        or not marker["target_semantics"]
                        or marker.get("automatic_cleanup") is not False
                        or not isinstance(
                            marker.get("manual_operator_action_required"), bool
                        )
                        or not isinstance(marker.get("retry_permitted"), bool)
                        or marker.get("retry_mode")
                        not in {
                            "normal",
                            "idempotent_verification_only",
                            "manual_reconciliation_required",
                        }
                        or (
                            marker_state in terminal_recovery_states
                            and (
                                not isinstance(marker.get("recovery_code"), str)
                                or not marker["recovery_code"]
                                or marker.get(
                                    "manual_operator_action_required"
                                )
                                is not True
                                or marker.get("retry_permitted") is not False
                                or marker.get("retry_mode")
                                != "manual_reconciliation_required"
                            )
                        )
                        or (
                            marker_state
                            in {"committed_retained", "committed_no_rollback"}
                            and (
                                not isinstance(marker.get("recovery_code"), str)
                                or not marker["recovery_code"]
                                or marker.get(
                                    "manual_operator_action_required"
                                )
                                is not True
                                or marker.get("retry_permitted") is not True
                                or marker.get("retry_mode")
                                != "idempotent_verification_only"
                            )
                        )
                        or (
                            marker_state
                            not in (
                                terminal_recovery_states
                                | {
                                    "committed_retained",
                                    "committed_no_rollback",
                                }
                            )
                            and (
                                marker.get("recovery_code") is not None
                                or marker.get(
                                    "manual_operator_action_required"
                                )
                                is not False
                                or marker.get("retry_permitted") is not True
                                or marker.get("retry_mode") != "normal"
                                or retained_trees != []
                            )
                        )
                    )
                )
            ):
                marker_error = FullDataBackupError(
                    "restore_cleanup_debt_marker_invalid",
                    "restore cleanup debt marker does not verify",
                )
                raise unverified_marker_error(marker_error, marker_identity)
            return marker, marker_identity

        marker_present = debt_marker.exists() or debt_marker.is_symlink()
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_dir():
                unsafe_error = FullDataBackupError(
                    "unsafe_restore_target", "restore target is unsafe"
                )
                if marker_present:
                    unsafe_marker, unsafe_marker_identity = read_marker()
                    set_validated_marker_evidence(
                        unsafe_error,
                        marker=unsafe_marker,
                        marker_identity=unsafe_marker_identity,
                        target_semantics=(
                            "restore_target_unsafe_state_unmodified"
                        ),
                    )
                raise unsafe_error
            if not replace:
                target_exists_error = FullDataBackupError(
                    "restore_target_exists",
                    "restore target exists and replace is false",
                )
                if marker_present:
                    visible_marker, visible_marker_identity = read_marker()
                    set_validated_marker_evidence(
                        target_exists_error,
                        marker=visible_marker,
                        marker_identity=visible_marker_identity,
                        target_semantics=(
                            "restore_target_exists_replace_false_no_action"
                        ),
                    )
                raise target_exists_error
        displaced_present_at_start = displaced.exists() or displaced.is_symlink()
        rollback_present_at_start = (
            rollback_install.exists() or rollback_install.is_symlink()
        )
        if (
            displaced_present_at_start or rollback_present_at_start
        ) and not marker_present:
            unowned_error = FullDataBackupError(
                "restore_cleanup_debt_unowned",
                "restore cleanup debt path has no verifiable operation marker",
            )
            evidence = retention_evidence(
                unowned_error.code,
                "unmarked_restore_artifacts_no_action",
                [],
                None,
                None,
            )
            evidence["retained_trees"] = [
                uncertain_tree_evidence(role, retained_path, None, unowned_error)
                for role, retained_path in (
                    ("displaced_target", displaced),
                    ("uncommitted_install", rollback_install),
                )
                if retained_path.exists() or retained_path.is_symlink()
            ]
            evidence["identity_bound"] = False
            set_cleanup_evidence(unowned_error, evidence)
            raise unowned_error
        if marker_present:
            marker, marker_identity = read_marker()
            expected_displaced_identity = (
                None
                if marker["displaced_identity"] is None
                else tuple(
                    int(value) for value in marker["displaced_identity"]
                )
            )
            state = str(marker["state"])
            installed_value = marker.get("installed_identity")
            expected_installed_identity = (
                None
                if installed_value is None
                else tuple(int(value) for value in installed_value)
            )

            def recovery_error(
                code: str,
                message: str,
                *,
                target_semantics: str,
                expected_target: Optional[Tuple[int, int]],
            ) -> FullDataBackupError:
                error = FullDataBackupError(code, message)
                set_recovery_state_evidence(
                    error,
                    target_semantics=target_semantics,
                    marker_identity=marker_identity,
                    expected_target=expected_target,
                    expected_displaced=expected_displaced_identity,
                    expected_installed=expected_installed_identity,
                    marker_trees=marker.get("retained_trees", []),
                    displaced_was_visible=displaced_present_at_start,
                    rollback_was_visible=rollback_present_at_start,
                )
                return error

            if (
                marker.get("backup_id") != manifest["backup_id"]
                or marker.get("manifest_digest")
                != verification["manifest_digest"]
            ):
                raise recovery_error(
                    "restore_cleanup_debt_conflict",
                    "cleanup debt belongs to a different backup closure",
                    target_semantics="restore_marker_backup_closure_conflict",
                    expected_target=expected_target_identity(marker),
                )
            if displaced_present_at_start:
                if expected_displaced_identity is None:
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "restore marker does not bind the visible displaced target",
                        target_semantics=(
                            "visible_displaced_target_unbound_by_marker"
                        ),
                        expected_target=expected_target_identity(marker),
                    )
                try:
                    if displaced.is_symlink() or not displaced.is_dir():
                        raise FullDataBackupError(
                            "restore_cleanup_debt_unsafe",
                            "restore cleanup debt is not a real directory",
                        )
                    _require_path_identity(
                        displaced,
                        expected_displaced_identity,
                        kind="directory",
                        code="restore_cleanup_debt_identity_drift",
                    )
                except FullDataBackupError as drift:
                    set_recovery_state_evidence(
                        drift,
                        target_semantics=(
                            "installed_target_state_unchanged_cleanup_debt_unresolved"
                        ),
                        marker_identity=marker_identity,
                        expected_target=expected_target_identity(marker),
                        expected_displaced=expected_displaced_identity,
                        expected_installed=expected_installed_identity,
                        marker_trees=marker.get("retained_trees", []),
                        displaced_was_visible=displaced_present_at_start,
                        rollback_was_visible=rollback_present_at_start,
                    )
                    raise
            if rollback_present_at_start:
                if rollback_install.is_symlink() or not rollback_install.is_dir():
                    raise recovery_error(
                        "restore_uncommitted_install_unsafe",
                        "uncommitted installation quarantine is not a real directory",
                        target_semantics=(
                            "contested_uncommitted_install_name_unsafe_no_action"
                        ),
                        expected_target=expected_target_identity(marker),
                    )
                if expected_installed_identity is None:
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "pre-install restore state cannot own an installation quarantine",
                        target_semantics=(
                            "unexpected_uncommitted_install_name_no_action"
                        ),
                        expected_target=expected_target_identity(marker),
                    )
                try:
                    _require_path_identity(
                        rollback_install,
                        expected_installed_identity,
                        kind="directory",
                        code="restore_uncommitted_install_identity_drift",
                    )
                except FullDataBackupError as drift:
                    set_recovery_state_evidence(
                        drift,
                        target_semantics=(
                            "original_target_state_unchanged_cleanup_debt_unresolved"
                        ),
                        marker_identity=marker_identity,
                        expected_target=expected_target_identity(marker),
                        expected_displaced=expected_displaced_identity,
                        expected_installed=expected_installed_identity,
                        marker_trees=marker.get("retained_trees", []),
                        displaced_was_visible=displaced_present_at_start,
                        rollback_was_visible=rollback_present_at_start,
                    )
                    raise

            if state in terminal_recovery_states:
                trees = marker.get("retained_trees", [])
                expected_terminal_target = expected_target_identity(marker)
                fresh_trees: List[Dict[str, Any]] = []
                try:
                    for item in trees:
                        retained_path = parent / str(item["name"])
                        fresh_trees.append(
                            retained_tree_record(
                                str(item["role"]),
                                retained_path,
                                tuple(
                                    int(value) for value in item["identity"]
                                ),
                            )
                        )
                except FullDataBackupError as drift:
                    set_cleanup_evidence(
                        drift,
                        retention_evidence(
                            drift.code,
                            str(marker["target_semantics"]),
                            trees,
                            marker_identity,
                            expected_terminal_target,
                        ),
                    )
                    raise
                target_evidence = target_custody_evidence(
                    expected_terminal_target
                )
                if (
                    expected_terminal_target is not None
                    and target_evidence["canonical_binding"] is not True
                ):
                    target_drift = FullDataBackupError(
                        "restore_terminal_target_identity_drift",
                        "terminal restore target no longer matches its retained journal",
                    )
                    drift_evidence = retention_evidence(
                        target_drift.code,
                        "terminal_target_missing_replaced_or_unbound",
                        fresh_trees,
                        marker_identity,
                        expected_terminal_target,
                    )
                    set_cleanup_evidence(target_drift, drift_evidence)
                    raise target_drift
                error = FullDataBackupError(
                    str(marker["recovery_code"]),
                    "restore recovery retained its marker and operation artifacts; manual cleanup is required before retry",
                )
                evidence = retention_evidence(
                    str(marker["recovery_code"]),
                    str(marker["target_semantics"]),
                    fresh_trees,
                    marker_identity,
                    expected_terminal_target,
                )
                set_cleanup_evidence(error, evidence)
                raise error

            target_present = target.exists() or target.is_symlink()
            if state == "prepared":
                assert expected_displaced_identity is not None
                if rollback_present_at_start:
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "prepared restore state has an unexpected installation quarantine",
                        target_semantics=(
                            "prepared_state_unexpected_quarantine_no_action"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                if target_present and displaced_present_at_start:
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "prepared restore state has both original target names",
                        target_semantics=(
                            "prepared_duplicate_original_target_names_no_action"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                if target_present:
                    try:
                        _require_path_identity(
                            target,
                            expected_displaced_identity,
                            kind="directory",
                            code="restore_prepared_target_identity_drift",
                        )
                    except FullDataBackupError as target_drift:
                        set_target_drift_evidence(
                            target_drift,
                            expected_identity=expected_displaced_identity,
                            target_semantics=(
                                "prepared_target_missing_replaced_or_unbound"
                            ),
                            marker_identity=marker_identity,
                        )
                        raise
                elif displaced_present_at_start:
                    try:
                        _rename_directory_noreplace(
                            displaced,
                            target,
                            expected_identity=expected_displaced_identity,
                            conflict_code="restore_prepared_target_conflict",
                            failure_code="restore_prepared_target_move_failed",
                        )
                    except FullDataBackupError as move_error:
                        if move_reached_expected_destination(move_error):
                            displaced_present_at_start = False
                            target_present = True
                        set_cleanup_evidence(
                            move_error,
                            retention_evidence(
                            move_error.code,
                            (
                                "original_target_restored_move_durability_uncertain"
                                if move_reached_expected_destination(move_error)
                                else "original_target_retained_at_displaced_name_destination_contested"
                            ),
                            [
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    (
                                        target
                                        if move_reached_expected_destination(move_error)
                                        else displaced
                                    ),
                                    expected_displaced_identity,
                                    move_error,
                                )
                            ],
                            marker_identity,
                            expected_displaced_identity,
                            ),
                        )
                        raise
                else:
                    raise recovery_error(
                        "restore_cleanup_debt_missing",
                        "prepared restore marker has no exact original target",
                        target_semantics=(
                            "prepared_original_target_missing_location_unknown"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                append_retained_recovery(
                    marker_identity=marker_identity,
                    state="prepared_recovered_retained",
                    code="restore_interrupted_prepared_recovered",
                    target_semantics="original_target_restored",
                    displaced_identity=expected_displaced_identity,
                    installed_identity=None,
                    expected_target=expected_displaced_identity,
                    message=(
                        "an interrupted prepared restore retained its original "
                        "target and control journal; manual cleanup is required"
                    ),
                )

            if state == "displaced":
                assert expected_displaced_identity is not None
                if rollback_present_at_start:
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "displaced restore state has an unexpected installation quarantine",
                        target_semantics=(
                            "displaced_state_unexpected_quarantine_no_action"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                if target_present:
                    if displaced_present_at_start:
                        raise recovery_error(
                            "restore_cleanup_debt_conflict",
                            "displaced restore state has both original target names",
                            target_semantics=(
                                "displaced_duplicate_original_target_names_no_action"
                            ),
                            expected_target=expected_displaced_identity,
                        )
                    try:
                        _require_path_identity(
                            target,
                            expected_displaced_identity,
                            kind="directory",
                            code="restore_recovered_target_identity_drift",
                        )
                    except FullDataBackupError as target_drift:
                        set_target_drift_evidence(
                            target_drift,
                            expected_identity=expected_displaced_identity,
                            target_semantics=(
                                "recovered_target_missing_replaced_or_unbound"
                            ),
                            marker_identity=marker_identity,
                        )
                        raise
                else:
                    if not displaced_present_at_start:
                        raise recovery_error(
                            "restore_cleanup_debt_missing",
                            "displaced restore marker has no exact old target",
                            target_semantics=(
                                "displaced_original_target_missing_location_unknown"
                            ),
                            expected_target=expected_displaced_identity,
                        )
                    try:
                        _rename_directory_noreplace(
                            displaced,
                            target,
                            expected_identity=expected_displaced_identity,
                            conflict_code="restore_recovered_target_conflict",
                            failure_code="restore_recovered_target_move_failed",
                        )
                    except FullDataBackupError as move_error:
                        if move_reached_expected_destination(move_error):
                            displaced_present_at_start = False
                            target_present = True
                        set_cleanup_evidence(
                            move_error,
                            retention_evidence(
                            move_error.code,
                            (
                                "original_target_restored_move_durability_uncertain"
                                if move_reached_expected_destination(move_error)
                                else "original_target_retained_at_displaced_name_destination_contested"
                            ),
                            [
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    (
                                        target
                                        if move_reached_expected_destination(move_error)
                                        else displaced
                                    ),
                                    expected_displaced_identity,
                                    move_error,
                                )
                            ],
                            marker_identity,
                            expected_displaced_identity,
                            ),
                        )
                        raise
                append_retained_recovery(
                    marker_identity=marker_identity,
                    state="displaced_recovered_retained",
                    code="restore_interrupted_target_recovered",
                    target_semantics="original_target_restored",
                    displaced_identity=expected_displaced_identity,
                    installed_identity=None,
                    expected_target=expected_displaced_identity,
                    message=(
                        "an interrupted restore returned its displaced target "
                        "and retained its control journal; manual cleanup is required"
                    ),
                )

            if state == "installed":
                assert expected_displaced_identity is not None
                assert expected_installed_identity is not None
                target_identity: Optional[Tuple[int, int]] = None
                if target_present:
                    try:
                        target_identity = _path_identity(
                            target, kind="directory"
                        )
                        if target_identity not in {
                            expected_installed_identity,
                            expected_displaced_identity,
                        }:
                            raise FullDataBackupError(
                                "restore_installed_identity_drift",
                                "installed restore target identity differs from its marker",
                            )
                    except FullDataBackupError as target_drift:
                        set_target_drift_evidence(
                            target_drift,
                            expected_identity=expected_installed_identity,
                            target_semantics=(
                                "uncommitted_install_target_missing_"
                                "replaced_or_unbound"
                            ),
                            marker_identity=marker_identity,
                            trees=marker.get("retained_trees", []),
                        )
                        raise
                if (
                    target_identity == expected_displaced_identity
                    and displaced_present_at_start
                ):
                    raise recovery_error(
                        "restore_cleanup_debt_conflict",
                        "uncommitted restore has both names for its displaced target",
                        target_semantics=(
                            "installed_duplicate_displaced_target_names_no_action"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                if target_identity == expected_installed_identity:
                    if rollback_present_at_start:
                        raise recovery_error(
                            "restore_cleanup_debt_conflict",
                            "uncommitted restore has two installation quarantine names",
                            target_semantics=(
                                "installed_duplicate_uncommitted_install_names_no_action"
                            ),
                            expected_target=expected_installed_identity,
                        )
                    if not displaced_present_at_start:
                        raise recovery_error(
                            "restore_cleanup_debt_missing",
                            "uncommitted restore has no exact displaced target to restore",
                            target_semantics=(
                                "installed_displaced_target_missing_location_unknown"
                            ),
                            expected_target=expected_installed_identity,
                        )
                    if not self._restored_target_matches(
                        target, manifest["members"]
                    ):
                        content_drift = FullDataBackupError(
                            "restore_installed_content_drift",
                            "uncommitted installed target differs from its backup closure",
                        )
                        set_target_drift_evidence(
                            content_drift,
                            expected_identity=expected_installed_identity,
                            target_semantics=(
                                "uncommitted_install_content_unverified"
                            ),
                            marker_identity=marker_identity,
                            trees=marker.get("retained_trees", []),
                        )
                        raise content_drift
                    try:
                        _rename_directory_noreplace(
                            target,
                            rollback_install,
                            expected_identity=expected_installed_identity,
                            conflict_code="restore_uncommitted_install_conflict",
                            failure_code="restore_uncommitted_install_move_failed",
                        )
                    except FullDataBackupError as move_error:
                        if move_reached_expected_destination(move_error):
                            rollback_present_at_start = True
                            target_present = False
                        set_cleanup_evidence(
                            move_error,
                            retention_evidence(
                            move_error.code,
                            "uncommitted_install_move_durability_or_destination_uncertain",
                            [
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    displaced,
                                    expected_displaced_identity,
                                    move_error,
                                ),
                                uncertain_tree_evidence(
                                    (
                                        "uncommitted_install"
                                        if move_reached_expected_destination(move_error)
                                        else "failed_install_at_target"
                                    ),
                                    (
                                        rollback_install
                                        if move_reached_expected_destination(move_error)
                                        else target
                                    ),
                                    expected_installed_identity,
                                    move_error,
                                ),
                            ],
                            marker_identity,
                            expected_installed_identity,
                            ),
                        )
                        raise
                    rollback_present_at_start = True
                    target_present = False
                if not target_present:
                    if not displaced_present_at_start:
                        raise recovery_error(
                            "restore_cleanup_debt_missing",
                            "uncommitted restore has no exact displaced target to restore",
                            target_semantics=(
                                "installed_displaced_target_missing_location_unknown"
                            ),
                            expected_target=expected_displaced_identity,
                        )
                    try:
                        _rename_directory_noreplace(
                            displaced,
                            target,
                            expected_identity=expected_displaced_identity,
                            conflict_code="restore_recovered_target_conflict",
                            failure_code="restore_recovered_target_move_failed",
                        )
                    except FullDataBackupError as move_error:
                        if move_reached_expected_destination(move_error):
                            displaced_present_at_start = False
                            target_present = True
                        set_cleanup_evidence(
                            move_error,
                            retention_evidence(
                            move_error.code,
                            (
                                "original_target_restored_move_durability_uncertain"
                                if move_reached_expected_destination(move_error)
                                else "displaced_target_and_uncommitted_install_retained_destination_contested"
                            ),
                            [
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    (
                                        target
                                        if move_reached_expected_destination(move_error)
                                        else displaced
                                    ),
                                    expected_displaced_identity,
                                    move_error,
                                ),
                                uncertain_tree_evidence(
                                    "uncommitted_install",
                                    rollback_install,
                                    expected_installed_identity,
                                    move_error,
                                ),
                            ],
                            marker_identity,
                            expected_displaced_identity,
                            ),
                        )
                        raise
                    displaced_present_at_start = False
                    target_present = True
                else:
                    try:
                        _require_path_identity(
                            target,
                            expected_displaced_identity,
                            kind="directory",
                            code="restore_recovered_target_identity_drift",
                        )
                    except FullDataBackupError as target_drift:
                        retained_trees: List[Mapping[str, Any]] = []
                        if rollback_present_at_start:
                            retained_trees.append(
                                uncertain_tree_evidence(
                                    "uncommitted_install",
                                    rollback_install,
                                    expected_installed_identity,
                                    target_drift,
                                )
                            )
                        set_target_drift_evidence(
                            target_drift,
                            expected_identity=expected_displaced_identity,
                            target_semantics=(
                                "original_target_restoration_identity_drift"
                            ),
                            marker_identity=marker_identity,
                            trees=retained_trees,
                        )
                        raise
                if not rollback_present_at_start:
                    raise recovery_error(
                        "restore_uncommitted_install_missing",
                        "uncommitted installation quarantine is unavailable for retention",
                        target_semantics=(
                            "original_target_restored_uncommitted_install_missing"
                        ),
                        expected_target=expected_displaced_identity,
                    )
                if not self._restored_target_matches(
                    rollback_install, manifest["members"]
                ):
                    content_drift = FullDataBackupError(
                        "restore_uncommitted_install_content_drift",
                        "uncommitted installation quarantine differs from its backup closure",
                    )
                    evidence = retention_evidence(
                        content_drift.code,
                        (
                            "original_target_restored_uncommitted_install_"
                            "content_unverified"
                        ),
                        [
                            uncertain_tree_evidence(
                                "uncommitted_install",
                                rollback_install,
                                expected_installed_identity,
                                content_drift,
                            )
                        ],
                        marker_identity,
                        expected_displaced_identity,
                    )
                    evidence["target"] = target_custody_evidence(
                        expected_displaced_identity
                    )
                    evidence["identity_bound"] = False
                    set_cleanup_evidence(content_drift, evidence)
                    raise content_drift
                try:
                    retained_install = retained_tree_record(
                        "uncommitted_install",
                        rollback_install,
                        expected_installed_identity,
                    )
                except FullDataBackupError as retention_drift:
                    evidence = retention_evidence(
                        retention_drift.code,
                        (
                            "original_target_restored_uncommitted_install_"
                            "identity_or_measurement_drift"
                        ),
                        [
                            uncertain_tree_evidence(
                                "uncommitted_install",
                                rollback_install,
                                expected_installed_identity,
                                retention_drift,
                            )
                        ],
                        marker_identity,
                        expected_displaced_identity,
                    )
                    evidence["target"] = target_custody_evidence(
                        expected_displaced_identity
                    )
                    evidence["identity_bound"] = False
                    set_cleanup_evidence(retention_drift, evidence)
                    raise
                append_retained_recovery(
                    marker_identity=marker_identity,
                    state="installed_rolled_back_retained",
                    code="restore_interrupted_install_rolled_back",
                    target_semantics="original_target_restored",
                    displaced_identity=expected_displaced_identity,
                    installed_identity=expected_installed_identity,
                    trees=[retained_install],
                    expected_target=expected_displaced_identity,
                    message=(
                        "an uncommitted installation was rolled back to its exact "
                        "displaced target; the installation and journal were retained"
                    ),
                )

            assert state in {
                "committed",
                "committed_retained",
                "committed_no_rollback",
            }
            assert expected_installed_identity is not None
            if rollback_present_at_start:
                raise recovery_error(
                    "restore_cleanup_debt_conflict",
                    "committed restore state has an unexpected installation quarantine",
                    target_semantics=(
                        "committed_state_unexpected_quarantine_no_action"
                    ),
                    expected_target=expected_installed_identity,
                )
            try:
                if not target_present:
                    raise FullDataBackupError(
                        "restore_cleanup_debt_missing",
                        "committed restore marker has no installed target",
                    )
                _require_path_identity(
                    target,
                    expected_installed_identity,
                    kind="directory",
                    code="restore_installed_identity_drift",
                )
                if not self._restored_target_matches(
                    target, manifest["members"]
                ):
                    raise FullDataBackupError(
                        "restore_cleanup_debt_conflict",
                        "committed target differs from this backup closure",
                    )
            except FullDataBackupError as target_drift:
                target_evidence = target_custody_evidence(
                    expected_installed_identity
                )
                if target_drift.code == "restore_cleanup_debt_conflict":
                    target_evidence.update(
                        {
                            "path": None,
                            "content_verified": False,
                            "custody": (
                                "target_identity_bound_content_unverified_"
                                "no_action_path"
                            ),
                        }
                    )
                evidence = retention_evidence(
                    target_drift.code,
                    "committed_target_missing_replaced_or_content_unverified",
                    marker.get("retained_trees", []),
                    marker_identity,
                    expected_installed_identity,
                )
                evidence["target"] = target_evidence
                evidence["identity_bound"] = False
                set_cleanup_evidence(target_drift, evidence)
                raise
            debt_error: Optional[BaseException] = None
            retained_cleanup: Optional[Dict[str, Any]] = None
            if displaced_present_at_start:
                assert expected_displaced_identity is not None
                try:
                    retained_cleanup = _retained_tree_storage_receipt(
                        displaced,
                        expected_identity=expected_displaced_identity,
                    )
                    retained_record = retained_tree_record(
                        "displaced_target",
                        displaced,
                        expected_displaced_identity,
                    )
                    if state != "committed_retained":
                        marker_identity = _write_json_control(
                            debt_marker,
                            marker_value(
                                "committed_retained",
                                expected_displaced_identity,
                                expected_installed_identity,
                                recovery_code=(
                                    "restore_displaced_retained_manual_cleanup_required"
                                ),
                                target_semantics="installed_target_verified",
                                retained_trees=[retained_record],
                            ),
                            replace_identity=marker_identity,
                        )
                except BaseException as cleanup:
                    debt_error = cleanup
            if debt_error is None and retained_cleanup is None:
                if (
                    state != "committed_no_rollback"
                    or marker.get("recovery_code") is None
                ):
                    try:
                        marker_identity = _write_json_control(
                            debt_marker,
                            marker_value(
                                "committed_no_rollback",
                                expected_displaced_identity,
                                expected_installed_identity,
                                recovery_code=(
                                    "restore_commit_marker_retained_manual_cleanup_required"
                                ),
                                target_semantics="installed_target_verified",
                            ),
                            replace_identity=marker_identity,
                        )
                    except BaseException as cleanup:
                        debt_error = cleanup
            try:
                _require_path_identity(
                    target,
                    expected_installed_identity,
                    kind="directory",
                    code="restore_idempotent_target_identity_drift",
                )
            except FullDataBackupError as cause:
                drift = FullDataBackupError(
                    "restore_idempotent_target_identity_drift",
                    "committed restore target changed during idempotent verification",
                )
                evidence = cleanup_state(
                    cause,
                    retained=retained_cleanup,
                    retained_marker_identity=marker_identity,
                    retained_tree_identity=(
                        expected_displaced_identity
                        if displaced_present_at_start
                        else None
                    ),
                    installed_target_identity=expected_installed_identity,
                )
                evidence["target_semantics"] = (
                    "committed_verified_target_replaced_no_action"
                )
                if debt_error is not None:
                    evidence["prior_cleanup_error_code"] = _failure_code(
                        debt_error
                    )
                set_cleanup_evidence(drift, evidence)
                raise drift from cause
            return committed_result(
                claims=verification["corpus_recovery_claims"],
                application=verification["application_recovery_audit"],
                opportunity_index=verification["opportunity_index_audit"],
                jobs=verification["data_foundation_job_audit"],
                current_refresh=verification["current_refresh_audit"],
                legacy_query=verification["legacy_query_audit"],
                cleanup=cleanup_state(
                    debt_error,
                    retained=retained_cleanup,
                    retained_marker_identity=marker_identity,
                    retained_tree_identity=(
                        expected_displaced_identity
                        if displaced_present_at_start
                        else None
                    ),
                    installed_target_identity=expected_installed_identity,
                ),
                idempotent=True,
            )
        if replace and target.exists():
            idempotent_target_identity = _path_identity(
                target, kind="directory"
            )
            if self._restored_target_matches(target, manifest["members"]):
                try:
                    _require_path_identity(
                        target,
                        idempotent_target_identity,
                        kind="directory",
                        code="restore_idempotent_target_identity_drift",
                    )
                except FullDataBackupError as cause:
                    drift = FullDataBackupError(
                        "restore_idempotent_target_identity_drift",
                        "idempotent restore target changed after verification",
                    )
                    evidence = cleanup_state(
                        cause,
                        installed_target_identity=idempotent_target_identity,
                    )
                    evidence["target_semantics"] = (
                        "idempotent_verified_target_replaced_no_action"
                    )
                    set_cleanup_evidence(drift, evidence)
                    raise drift from cause
                return committed_result(
                    claims=verification["corpus_recovery_claims"],
                    application=verification["application_recovery_audit"],
                    opportunity_index=verification["opportunity_index_audit"],
                    jobs=verification["data_foundation_job_audit"],
                    current_refresh=verification["current_refresh_audit"],
                    legacy_query=verification["legacy_query_audit"],
                    cleanup=cleanup_state(
                        installed_target_identity=idempotent_target_identity
                    ),
                    idempotent=True,
                )
        restore_logical_bytes = sum(
            int(member["byte_length"])
            for member in manifest["members"]
        )
        operation = uuid.uuid4().hex
        operation_id = "full-data-restore-" + operation
        capacity_lease = None
        try:
            capacity_lease = CapacityReservationCoordinator(
                self.capacity_control_root,
                create_registry=True,
            ).acquire(
                target_path=parent,
                operation_id=operation_id,
                operation_type="full_data_restore",
                # The old target remains allocated during the staged copy.
                # Current free-space measurement already accounts for it, so
                # the new exact closure is the additional operation peak.
                build_peak_bytes=restore_logical_bytes,
                untouched_reserve_bytes=self.reserve_bytes,
                idempotency_key="full-data-restore:" + operation,
            )
            capacity_lease.start_auto_renew()
        except CapacityReservationError as exc:
            if capacity_lease is not None:
                try:
                    capacity_lease.close()
                except CapacityReservationError:
                    pass
            raise _translate_capacity_error(exc) from exc
        except Exception as exc:
            if capacity_lease is not None:
                try:
                    capacity_lease.close()
                except CapacityReservationError:
                    pass
            raise FullDataBackupError(
                "capacity_reservation_start_failed",
                "restore capacity reservation heartbeat could not start",
            ) from exc
        assert capacity_lease is not None
        capacity_progress = lambda: self._capacity_progress(capacity_lease)
        stage = parent / (".full-data-restore-stage-" + operation)
        failed_install = parent / (".full-data-restore-failed-install-" + operation)
        installed = False
        restore_completed = False
        retention_recorded = False
        displaced_present = False
        stage_identity: Optional[Tuple[int, int]] = None
        installed_identity: Optional[Tuple[int, int]] = None
        displaced_identity: Optional[Tuple[int, int]] = None
        debt_marker_identity: Optional[Tuple[int, int]] = None
        try:
            stage.mkdir(mode=0o700)
            stage_identity = _path_identity(stage, kind="directory")
            self._capacity_progress(capacity_lease, force=True)
            for member in manifest["members"]:
                source = bundle / MEMBERS_DIRECTORY / PurePosixPath(member["path"])
                destination = stage / PurePosixPath(member["path"])
                self._copy_verified_member(
                    source,
                    destination,
                    member,
                    progress=capacity_progress,
                )
            capacity_progress()
            staged_corpus = stage / "corpus" / CORPUS_DATABASE_NAME
            staged_claims = _corpus_audit(staged_corpus)
            if staged_claims != manifest["corpus_recovery_claims"]:
                raise FullDataBackupError("staged_restore_claims_mismatch", "staged corpus claims do not verify")
            capacity_progress()
            staged_application_audit = self._application_state_audit(
                stage, manifest["members"]
            )
            if staged_application_audit != verification["application_recovery_audit"]:
                raise FullDataBackupError(
                    "staged_application_restore_mismatch",
                    "staged application recovery snapshots do not verify",
                )
            capacity_progress()
            staged_index_audit = self._opportunity_index_member_audit(
                stage, manifest["members"]
            )
            if staged_index_audit != verification["opportunity_index_audit"]:
                raise FullDataBackupError(
                    "staged_opportunity_index_mismatch",
                    "staged opportunity evidence index does not verify",
                )
            capacity_progress()
            staged_job_audit = _data_foundation_job_audit(stage, manifest["members"])
            if staged_job_audit != verification["data_foundation_job_audit"]:
                raise FullDataBackupError(
                    "staged_data_foundation_jobs_mismatch",
                    "staged data-foundation job receipts do not verify",
                )
            capacity_progress()
            staged_current_refresh_audit = (
                _current_refresh_audit(stage, manifest["members"])
                if "current_refresh_closure" in manifest
                else verification["current_refresh_audit"]
            )
            if staged_current_refresh_audit != verification["current_refresh_audit"]:
                raise FullDataBackupError(
                    "staged_current_refresh_mismatch",
                    "staged current refresh custody or query oracle does not verify",
                )
            capacity_progress()
            staged_legacy_query_audit = (
                _legacy_query_audit(stage, manifest["members"])
                if "legacy_query_closure" in manifest
                else verification["legacy_query_audit"]
            )
            if staged_legacy_query_audit != verification["legacy_query_audit"]:
                raise FullDataBackupError(
                    "staged_legacy_query_mismatch",
                    "staged legacy query custody or query oracle does not verify",
                )
            capacity_progress()
            restored_paths = {
                path.relative_to(stage).as_posix(): path for path in _walk_regular(stage)
            }
            expected_paths = {member["path"] for member in manifest["members"]}
            if set(restored_paths) != expected_paths:
                raise FullDataBackupError("staged_restore_inexact", "staged restore is not an exact closure")
            self._capacity_progress(capacity_lease, force=True)
            if target.exists():
                if displaced.exists() or displaced.is_symlink():
                    raise FullDataBackupError(
                        "restore_displaced_conflict",
                        "restore displaced path appeared during staging",
                    )
                displaced_identity = _path_identity(target, kind="directory")
                debt_marker_identity = _write_json_control(
                    debt_marker,
                    marker_value(
                        "prepared", displaced_identity, installed_identity=None
                    ),
                )
                _require_path_identity(
                    target,
                    displaced_identity,
                    kind="directory",
                    code="restore_target_identity_drift",
                )
                if displaced.exists() or displaced.is_symlink():
                    assert stage_identity is not None
                    staged_tree = retained_tree_record(
                        "staged_restore", stage, stage_identity
                    )
                    retention_recorded = True
                    append_retained_recovery(
                        marker_identity=debt_marker_identity,
                        state="prepared_conflict_retained",
                        code="restore_displaced_conflict",
                        target_semantics="original_target_unchanged",
                        displaced_identity=displaced_identity,
                        installed_identity=None,
                        trees=[staged_tree],
                        expected_target=displaced_identity,
                        message=(
                            "restore displaced path appeared before publication; "
                            "the stage and control journal were retained"
                        ),
                    )
                try:
                    _rename_directory_noreplace(
                        target,
                        displaced,
                        expected_identity=displaced_identity,
                        conflict_code="restore_displaced_conflict",
                        failure_code="restore_displacement_failed",
                    )
                except FullDataBackupError as move_error:
                    if move_reached_expected_destination(move_error):
                        displaced_present = True
                    raise
                displaced_present = True
                debt_marker_identity = _write_json_control(
                    debt_marker,
                    marker_value(
                        "displaced", displaced_identity, installed_identity=None
                    ),
                    replace_identity=debt_marker_identity,
                )
            try:
                assert stage_identity is not None
                if target.exists() or target.is_symlink():
                    raise FullDataBackupError(
                        "restore_install_conflict",
                        "restore target appeared before installation",
                    )
                try:
                    _rename_directory_noreplace(
                        stage,
                        target,
                        expected_identity=stage_identity,
                        conflict_code="restore_install_conflict",
                        failure_code="restore_install_failed",
                    )
                except FullDataBackupError as move_error:
                    if move_reached_expected_destination(move_error):
                        installed = True
                        installed_identity = stage_identity
                    raise
                installed = True
                installed_identity = stage_identity
                if displaced_present:
                    assert (
                        displaced_identity is not None
                        and debt_marker_identity is not None
                    )
                    debt_marker_identity = _write_json_control(
                        debt_marker,
                        marker_value(
                            "installed",
                            displaced_identity,
                            installed_identity,
                        ),
                        replace_identity=debt_marker_identity,
                    )
            except Exception as original_install:
                if displaced_present and not target.exists():
                    try:
                        assert displaced_identity is not None
                        _require_path_identity(
                            displaced,
                            displaced_identity,
                            kind="directory",
                            code="restore_displaced_identity_drift",
                        )
                        try:
                            _rename_directory_noreplace(
                                displaced,
                                target,
                                expected_identity=displaced_identity,
                                conflict_code="restore_install_rollback_conflict",
                                failure_code="restore_install_rollback_move_failed",
                            )
                        except FullDataBackupError as move_error:
                            if move_reached_expected_destination(move_error):
                                displaced_present = False
                            raise
                        displaced_present = False
                        if debt_marker_identity is not None:
                            trees: List[Dict[str, Any]] = []
                            if stage.exists() and stage_identity is not None:
                                trees.append(
                                    retained_tree_record(
                                        "staged_restore", stage, stage_identity
                                    )
                                )
                            retention_recorded = True
                            evidence = append_retention_marker(
                                marker_identity=debt_marker_identity,
                                state="install_failure_rolled_back_retained",
                                code="restore_install_failure_rolled_back_retained",
                                target_semantics="original_target_restored",
                                displaced_identity=displaced_identity,
                                installed_identity=installed_identity,
                                trees=trees,
                                expected_target=displaced_identity,
                            )
                            try:
                                original_install.cleanup_evidence = evidence  # type: ignore[attr-defined]
                            except (AttributeError, TypeError):
                                pass
                    except BaseException as cleanup:
                        _raise_cleanup_failure(
                            "restore_install_rollback_failed",
                            "failed restore installation could not restore the displaced target",
                            original_install,
                            cleanup,
                        )
                raise
            final_claims = _corpus_audit(target / "corpus" / CORPUS_DATABASE_NAME)
            if final_claims != manifest["corpus_recovery_claims"]:
                raise FullDataBackupError("installed_restore_claims_mismatch", "installed corpus claims do not verify")
            final_application_audit = self._application_state_audit(
                target, manifest["members"]
            )
            final_index_audit = self._opportunity_index_member_audit(
                target, manifest["members"]
            )
            final_job_audit = _data_foundation_job_audit(target, manifest["members"])
            final_current_refresh_audit = (
                _current_refresh_audit(target, manifest["members"])
                if "current_refresh_closure" in manifest
                else verification["current_refresh_audit"]
            )
            final_legacy_query_audit = (
                _legacy_query_audit(target, manifest["members"])
                if "legacy_query_closure" in manifest
                else verification["legacy_query_audit"]
            )
            if (
                final_application_audit != verification["application_recovery_audit"]
                or final_index_audit != verification["opportunity_index_audit"]
                or final_job_audit != verification["data_foundation_job_audit"]
                or final_current_refresh_audit
                != verification["current_refresh_audit"]
                or final_legacy_query_audit
                != verification["legacy_query_audit"]
            ):
                raise FullDataBackupError(
                    "installed_managed_state_mismatch",
                    "installed managed application state does not verify",
                )
            # Post-install verification is the commit point.  Retain the exact
            # displaced target until every final audit passes so any earlier
            # exception can atomically put it back.
            self._capacity_progress(capacity_lease, force=True)
            capacity_lease.close()
            if displaced_present:
                assert (
                    displaced_identity is not None
                    and installed_identity is not None
                    and debt_marker_identity is not None
                )
                try:
                    # The committed marker is itself the durable commit point.
                    # Its file and parent directory are fsynced by the control
                    # publisher before in-memory completion is acknowledged.
                    debt_marker_identity = _write_json_control(
                        debt_marker,
                        marker_value(
                            "committed",
                            displaced_identity,
                            installed_identity,
                        ),
                        replace_identity=debt_marker_identity,
                    )
                except BaseException as commit_marker_error:
                    try:
                        # A directory-fsync error can occur after the atomic
                        # replacement became visible.  Re-establish a durable
                        # installed marker before the normal failure rollback.
                        observed_marker, observed_identity = read_marker()
                        if (
                            observed_marker.get("backup_id")
                            != manifest["backup_id"]
                            or observed_marker.get("manifest_digest")
                            != verification["manifest_digest"]
                            or observed_marker.get("state")
                            not in {"installed", "committed"}
                        ):
                            raise FullDataBackupError(
                                "restore_commit_marker_state_uncertain",
                                "failed commit publication left an unexpected marker state",
                            )
                        if observed_marker["state"] == "committed":
                            observed_identity = _write_json_control(
                                debt_marker,
                                marker_value(
                                    "installed",
                                    displaced_identity,
                                    installed_identity,
                                ),
                                replace_identity=observed_identity,
                            )
                        debt_marker_identity = observed_identity
                    except BaseException as marker_cleanup_error:
                        _raise_cleanup_failure(
                            "restore_commit_marker_failure_cleanup_failed",
                            "failed commit marker could not be returned to a rollback-safe state",
                            commit_marker_error,
                            marker_cleanup_error,
                        )
                    raise
            restore_completed = True
            displaced_cleanup_error: Optional[BaseException] = None
            retained_cleanup: Optional[Dict[str, Any]] = None
            if displaced_present:
                try:
                    assert displaced_identity is not None
                    assert debt_marker_identity is not None
                    _require_path_identity(
                        displaced,
                        displaced_identity,
                        kind="directory",
                        code="restore_displaced_identity_drift",
                    )
                    retained_cleanup = _retained_tree_storage_receipt(
                        displaced,
                        expected_identity=displaced_identity,
                    )
                    retained_record = retained_tree_record(
                        "displaced_target", displaced, displaced_identity
                    )
                    debt_marker_identity = _write_json_control(
                        debt_marker,
                        marker_value(
                            "committed_retained",
                            displaced_identity,
                            installed_identity,
                            recovery_code=(
                                "restore_displaced_retained_manual_cleanup_required"
                            ),
                            target_semantics="installed_target_verified",
                            retained_trees=[retained_record],
                        ),
                        replace_identity=debt_marker_identity,
                    )
                except BaseException as cleanup:
                    # Installation, exact audits, and reservation release have
                    # already committed.  The old target and any uncertain
                    # replacement remain untouched as explicit cleanup debt.
                    displaced_cleanup_error = cleanup
            return committed_result(
                claims=final_claims,
                application=final_application_audit,
                opportunity_index=final_index_audit,
                jobs=final_job_audit,
                current_refresh=final_current_refresh_audit,
                legacy_query=final_legacy_query_audit,
                cleanup=cleanup_state(
                    displaced_cleanup_error,
                    retained=retained_cleanup,
                    retained_marker_identity=debt_marker_identity,
                    retained_tree_identity=(
                        displaced_identity if displaced_present else None
                    ),
                    installed_target_identity=installed_identity,
                ),
                idempotent=False,
            )
        finally:
            original = sys.exc_info()[1]
            cleanup_error: Optional[BaseException] = None
            try:
                if not restore_completed and not retention_recorded:
                    retained_trees: List[Dict[str, Any]] = []
                    recovery_state: Optional[str] = None
                    recovery_code: Optional[str] = None
                    target_semantics = "restore_state_uncertain"
                if installed and not restore_completed and not retention_recorded:
                    if displaced_present:
                        if not displaced.exists() or displaced.is_symlink():
                            raise FullDataBackupError(
                                "restore_rollback_missing",
                                "displaced restore target is unavailable for rollback",
                            )
                        assert displaced_identity is not None
                        _require_path_identity(
                            displaced,
                            displaced_identity,
                            kind="directory",
                            code="restore_rollback_displaced_identity_drift",
                        )
                        if failed_install.exists() or failed_install.is_symlink():
                            raise FullDataBackupError(
                                "restore_rollback_conflict",
                                "failed-install quarantine path already exists",
                            )
                        if target.exists() or target.is_symlink():
                            assert installed_identity is not None
                            _require_path_identity(
                                target,
                                installed_identity,
                                kind="directory",
                                code="restore_rollback_installed_identity_drift",
                            )
                            try:
                                _rename_directory_noreplace(
                                    target,
                                    failed_install,
                                    expected_identity=installed_identity,
                                    conflict_code="restore_rollback_conflict",
                                    failure_code="restore_failed_install_move_failed",
                                )
                            except FullDataBackupError as move_error:
                                if move_reached_expected_destination(move_error):
                                    retained_trees.append(
                                        retained_tree_record(
                                            "failed_install",
                                            failed_install,
                                            installed_identity,
                                        )
                                    )
                                    installed = False
                                raise
                            retained_trees.append(
                                retained_tree_record(
                                    "failed_install",
                                    failed_install,
                                    installed_identity,
                                )
                            )
                        try:
                            _rename_directory_noreplace(
                                displaced,
                                target,
                                expected_identity=displaced_identity,
                                conflict_code="restore_recovered_target_conflict",
                                failure_code="restore_recovered_target_move_failed",
                            )
                        except FullDataBackupError as move_error:
                            if move_reached_expected_destination(move_error):
                                displaced_present = False
                                installed = False
                                retained_trees.append(
                                    uncertain_tree_evidence(
                                        "displaced_target",
                                        target,
                                        displaced_identity,
                                        move_error,
                                    )
                                )
                            raise
                        displaced_present = False
                        installed = False
                        recovery_state = "failure_rolled_back_retained"
                        recovery_code = "restore_failure_rolled_back_retained"
                        target_semantics = "original_target_restored"
                    elif target.exists() or target.is_symlink():
                        assert installed_identity is not None
                        retained_trees.append(
                            retained_tree_record(
                                "failed_install_at_target",
                                target,
                                installed_identity,
                            )
                        )
                        recovery_state = "failed_install_at_target_retained"
                        recovery_code = "restore_failed_install_at_target_retained"
                        target_semantics = "uncommitted_install_retained_at_target"
                if (
                    not installed
                    and not restore_completed
                    and not retention_recorded
                    and (stage.exists() or stage.is_symlink())
                ):
                    if stage_identity is None:
                        raise FullDataBackupError(
                            "restore_stage_ownership_unproven",
                            "restore stage identity was not captured",
                        )
                    retained_trees.append(
                        retained_tree_record(
                            "staged_restore",
                            stage,
                            stage_identity,
                        )
                    )
                    if recovery_state is None:
                        recovery_state = "stage_failure_retained"
                        recovery_code = "restore_stage_failure_retained"
                        target_semantics = "target_not_modified_by_restore"
                if (
                    not restore_completed
                    and not retention_recorded
                    and displaced_present
                    and (displaced.exists() or displaced.is_symlink())
                    and not (target.exists() or target.is_symlink())
                ):
                    assert displaced_identity is not None
                    _require_path_identity(
                        displaced,
                        displaced_identity,
                        kind="directory",
                        code="restore_rollback_displaced_identity_drift",
                    )
                    try:
                        _rename_directory_noreplace(
                            displaced,
                            target,
                            expected_identity=displaced_identity,
                            conflict_code="restore_recovered_target_conflict",
                            failure_code="restore_recovered_target_move_failed",
                        )
                    except FullDataBackupError as move_error:
                        if move_reached_expected_destination(move_error):
                            displaced_present = False
                            retained_trees.append(
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    target,
                                    displaced_identity,
                                    move_error,
                                )
                            )
                        raise
                    displaced_present = False
                    recovery_state = "failure_rolled_back_retained"
                    recovery_code = "restore_failure_rolled_back_retained"
                    target_semantics = "original_target_restored"
                if (
                    not restore_completed
                    and not retention_recorded
                    and displaced_present
                    and displaced_identity is not None
                    and (displaced.exists() or displaced.is_symlink())
                    and (target.exists() or target.is_symlink())
                ):
                    recorded = {
                        tuple(int(value) for value in item["identity"])
                        for item in retained_trees
                        if isinstance(item.get("identity"), list)
                        and len(item["identity"]) == 2
                    }
                    if displaced_identity not in recorded:
                        retained_trees.append(
                            retained_tree_record(
                                "displaced_target",
                                displaced,
                                displaced_identity,
                            )
                        )
                    recovery_state = (
                        "rollback_destination_conflict_retained"
                    )
                    recovery_code = (
                        "restore_rollback_destination_conflict_retained"
                    )
                    target_semantics = (
                        "original_target_retained_at_displaced_name_"
                        "destination_contested"
                    )
                original_move = (
                    None
                    if original is None
                    else getattr(original, "move_evidence", None)
                )
                if isinstance(original_move, Mapping):
                    if (
                        original_move.get("destination_identity_bound")
                        is True
                    ):
                        target_semantics = (
                            "restore_move_completed_expected_identity_"
                            "durability_uncertain"
                        )
                    else:
                        target_semantics = (
                            "restore_move_completed_unexpected_identity_"
                            "state_uncertain"
                        )
                if (
                    not restore_completed
                    and not retention_recorded
                    and recovery_state is not None
                    and recovery_code is not None
                ):
                    value = marker_value(
                        recovery_state,
                        displaced_identity,
                        installed_identity,
                        recovery_code=recovery_code,
                        target_semantics=target_semantics,
                        retained_trees=retained_trees,
                    )
                    evidence_target_identity = expected_target_identity(value)
                    try:
                        debt_marker_identity = _write_json_control(
                            debt_marker,
                            value,
                            replace_identity=debt_marker_identity,
                        )
                    except BaseException as marker_error:
                        try:
                            set_cleanup_evidence(
                                marker_error,
                                retention_evidence(
                                    _failure_code(marker_error),
                                    target_semantics,
                                    retained_trees,
                                    debt_marker_identity,
                                    evidence_target_identity,
                                ),
                            )
                            marker_error.cleanup_evidence[  # type: ignore[attr-defined]
                                "intended_recovery_code"
                            ] = recovery_code
                        except (AttributeError, TypeError):
                            pass
                        raise
                    retention_recorded = True
                    evidence = retention_evidence(
                        recovery_code,
                        target_semantics,
                        retained_trees,
                        debt_marker_identity,
                        evidence_target_identity,
                    )
                    if original is not None:
                        set_cleanup_evidence(original, evidence)
            except BaseException as cleanup:
                if (
                    not restore_completed
                    and not isinstance(
                        getattr(cleanup, "cleanup_evidence", None), Mapping
                    )
                ):
                    try:
                        evidence_trees = list(retained_trees)
                        recorded_identities = {
                            tuple(int(value) for value in item["identity"])
                            for item in evidence_trees
                            if isinstance(item.get("identity"), list)
                            and len(item["identity"]) == 2
                        }
                        if (
                            displaced_present
                            and displaced_identity is not None
                            and displaced_identity not in recorded_identities
                        ):
                            evidence_trees.append(
                                uncertain_tree_evidence(
                                    "displaced_target",
                                    displaced,
                                    displaced_identity,
                                    cleanup,
                                )
                            )
                            recorded_identities.add(displaced_identity)
                        if (
                            installed
                            and installed_identity is not None
                            and installed_identity not in recorded_identities
                        ):
                            evidence_trees.append(
                                uncertain_tree_evidence(
                                    "failed_install_at_target",
                                    target,
                                    installed_identity,
                                    cleanup,
                                )
                            )
                            recorded_identities.add(installed_identity)
                        if (
                            stage_identity is not None
                            and stage_identity not in recorded_identities
                            and (stage.exists() or stage.is_symlink())
                        ):
                            evidence_trees.append(
                                uncertain_tree_evidence(
                                    "staged_restore",
                                    stage,
                                    stage_identity,
                                    cleanup,
                                )
                            )
                        cleanup.cleanup_evidence = retention_evidence(  # type: ignore[attr-defined]
                            _failure_code(cleanup),
                            target_semantics,
                            evidence_trees,
                            debt_marker_identity,
                            (
                                displaced_identity
                                if target_semantics
                                in {
                                    "original_target_restored",
                                    "original_target_unchanged",
                                    "target_not_modified_by_restore",
                                }
                                else installed_identity
                                if target_semantics
                                == "uncommitted_install_retained_at_target"
                                else None
                            ),
                        )
                    except BaseException:
                        # Evidence construction is best-effort and must never
                        # hide the original cleanup failure.
                        pass
                cleanup_error = cleanup
            try:
                capacity_lease.close()
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
            if cleanup_error is not None:
                if original is not None:
                    _raise_cleanup_failure(
                        "restore_failure_cleanup_failed",
                        "restore failure cleanup did not complete exactly",
                        original,
                        cleanup_error,
                    )
                raise cleanup_error


__all__ = [
    "ABSOLUTE_MAX_LOGICAL_BYTES",
    "DEFAULT_MAX_LOGICAL_BYTES",
    "DEFAULT_RESERVE_BYTES",
    "FULL_DATA_BACKUP_FORMAT",
    "FullDataBackupError",
    "FullDataBackupManager",
]
