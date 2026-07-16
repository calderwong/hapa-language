"""Offline, fail-closed staging for the operator-gated corpus v5 compaction.

This module never replaces the canonical corpus.  It makes a consistent
rollback snapshot, applies the operator-gated migration only to a staged copy,
builds a compact candidate with ``VACUUM INTO``, and returns a sealed receipt
plus an explicit activation plan for a later, quiesced operator window.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import struct
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

from .corpus import (
    CORPUS_APPLICATION_ID,
    CORPUS_DATABASE_NAME,
    CORPUS_SCHEMA_VERSION,
    CorpusError,
    CorpusStore,
)
from .events import canonical_json
from .wikidict_current_refresh import (
    CAPACITY_RECEIPT_TTL_SECONDS,
    _important_usage_capacity,
    capacity_receipt_is_live,
)


COMPACTION_RECEIPT_SCHEMA = "hapa.language.corpus-compaction-stage.v1"
SESSION_VERIFICATION_SCHEMA = "hapa.language.corpus-compaction-session-verification.v1"
ISOLATED_RESTORE_CAPACITY_SCHEMA = (
    "hapa.language.corpus-compaction-isolated-restore-capacity.v1"
)
ISOLATED_RESTORE_RECEIPT_SCHEMA = (
    "hapa.language.corpus-compaction-isolated-restore.v1"
)
OPERATION_LEASE_SCHEMA = "hapa.language.corpus-compaction-operation-lease.v1"
ROLLBACK_NAME = "rollback-snapshot.sqlite3"
CANDIDATE_NAME = "compacted-candidate.sqlite3"
RECEIPT_NAME = "compaction-receipt.json"
RESTORED_CANDIDATE_NAME = "restored-candidate.sqlite3"
RESTORE_RECEIPT_NAME = "isolated-restore-receipt.json"
MAX_LEASE_BYTES = 4096
MAX_SOURCE_BYTES = 128 * 1024 * 1024 * 1024
MAX_CONTENT_ROWS = 200_000_000
COPY_CHUNK_BYTES = 4 * 1024 * 1024
MAX_RECEIPT_BYTES = 1024 * 1024
CLONE_METADATA_HEADROOM_BYTES = 64 * 1024 * 1024
DEFAULT_UNTOUCHED_RESERVE_BYTES = 64 * 1024 * 1024 * 1024
HEX64 = frozenset("0123456789abcdef")
_SQLITE_HEADER = b"SQLite format 3\x00"
FINAL_PROBE_NAME = ".source-final-probe.sqlite3"
PHASE_NAMES = (
    "rollback_snapshot",
    "staged_copy",
    "vacuum_candidate",
    "source_final_probe",
)
RESTORE_CAPACITY_PHASES = (
    "before_clone",
    "after_clone",
    "after_verification",
)
ACTIVATION_PRECONDITIONS = (
    "quiesce every corpus reader and writer and keep them stopped",
    "checkpoint the canonical WAL with TRUNCATE and require a non-busy result",
    "close the checkpoint connection and require canonical -wal, -shm, and -journal sidecars to be absent",
    "verify the canonical path is still an owned single-link file on the recorded filesystem and inode",
    "create a fresh read-only logical snapshot and require its schema, content, and query digests to match the retained rollback snapshot",
    "obtain a new live capacity receipt and repeat the immediate-free reserve gate",
    "verify rollback and candidate SHA-256, mode 0600, and single-link identity",
    "fsync candidate, rollback, and both parent directories",
)
ACTIVATION_STEPS = (
    "atomically replace the canonical database with the verified candidate",
    "fsync the canonical parent directory",
    "reopen through CorpusStore so WAL and custody checks are re-established",
    "repeat integrity, foreign-key, schema, content, and query verification",
    "retain rollback until post-activation review is explicitly accepted",
)
ROLLBACK_PROCEDURE = (
    "quiesce every corpus reader and writer",
    "copy the verified rollback artifact to a new mode-0600 restore candidate",
    "fsync the restore candidate and parent",
    "atomically replace the failed canonical database with the restore candidate",
    "fsync the canonical parent and repeat all verification",
)


class CorpusCompactionError(RuntimeError):
    """A compaction stage could not be proven safe."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _wall_clock_utc() -> datetime:
    """Return the trusted process wall clock; caller data never substitutes for it."""

    return datetime.now(timezone.utc)


def _render_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _disk_usage(path: Path) -> Any:
    """Small patch boundary for phase-by-phase filesystem capacity tests."""

    return shutil.disk_usage(str(path))


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _sha256_json(
        {key: item for key, item in value.items() if key != "receipt_sha256"}
    )


def _is_digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in HEX64 for character in value)
    )


def _utc_datetime(value: str, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise CorpusCompactionError("timestamp_invalid", "%s must be UTC" % field)
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise CorpusCompactionError(
            "timestamp_invalid", "%s must be ISO-8601" % field
        ) from exc
    if parsed.tzinfo is None:
        raise CorpusCompactionError("timestamp_invalid", "%s must be UTC" % field)
    return parsed.astimezone(timezone.utc)


def _absolute_real(path: Union[str, Path], field: str) -> Path:
    selected = Path(os.path.abspath(os.path.expanduser(str(path))))
    try:
        resolved = selected.resolve(strict=True)
    except OSError as exc:
        raise CorpusCompactionError("path_unavailable", "%s is unavailable" % field) from exc
    if selected != resolved:
        raise CorpusCompactionError(
            "unsafe_path", "%s cannot contain symbolic-link aliases" % field
        )
    return selected


def _safe_regular(path: Path, field: str) -> os.stat_result:
    try:
        details = path.lstat()
    except OSError as exc:
        raise CorpusCompactionError("path_unavailable", "%s is unavailable" % field) from exc
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        or stat.S_IMODE(details.st_mode) & 0o022
    ):
        raise CorpusCompactionError(
            "unsafe_path", "%s must be an owned single-link regular file" % field
        )
    return details


def _safe_private_directory(path: Path, field: str) -> os.stat_result:
    try:
        details = path.lstat()
    except OSError as exc:
        raise CorpusCompactionError("path_unavailable", "%s is unavailable" % field) from exc
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        or stat.S_IMODE(details.st_mode) & 0o077
    ):
        raise CorpusCompactionError(
            "unsafe_path", "%s must be an owned, non-group-writable real directory" % field
        )
    return details


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _identity(details: os.stat_result) -> Tuple[int, int, int, int, int]:
    return (
        int(details.st_dev),
        int(details.st_ino),
        int(details.st_size),
        int(details.st_mtime_ns),
        stat.S_IMODE(details.st_mode),
    )


def _custody_identity(details: os.stat_result) -> Tuple[int, ...]:
    """Bind path and open-descriptor identity strongly enough for receipt reads."""

    return (
        int(details.st_dev),
        int(details.st_ino),
        int(details.st_size),
        int(details.st_mtime_ns),
        int(details.st_ctime_ns),
        int(details.st_nlink),
        int(details.st_uid),
        stat.S_IMODE(details.st_mode),
    )


def _reject_duplicate_json_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise CorpusCompactionError(
                "receipt_invalid", "persisted receipt contains a duplicate key"
            )
        value[key] = item
    return value


def _reject_nonfinite_json_number(_value: str) -> None:
    raise CorpusCompactionError(
        "receipt_invalid", "persisted receipt contains a non-finite number"
    )


def _read_bounded_json_regular(
    path: Path, *, maximum_bytes: int, field: str
) -> Dict[str, Any]:
    """Read one owned regular JSON file through a pinned no-follow descriptor."""

    before = _safe_regular(path, field)
    if before.st_size <= 0 or before.st_size > maximum_bytes:
        raise CorpusCompactionError(
            "receipt_invalid", "%s exceeds its byte bound" % field
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = -1
    payload = bytearray()
    try:
        descriptor = os.open(str(path), flags)
        opened = os.fstat(descriptor)
        if _custody_identity(opened) != _custody_identity(before):
            raise CorpusCompactionError(
                "identity_changed", "%s identity changed before read" % field
            )
        while len(payload) <= maximum_bytes:
            block = os.read(descriptor, min(COPY_CHUNK_BYTES, maximum_bytes + 1 - len(payload)))
            if not block:
                break
            payload.extend(block)
        after_open = os.fstat(descriptor)
    except OSError as exc:
        raise CorpusCompactionError(
            "receipt_invalid", "%s could not be read safely" % field
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    after = _safe_regular(path, field)
    if (
        len(payload) != before.st_size
        or len(payload) > maximum_bytes
        or _custody_identity(after_open) != _custody_identity(before)
        or _custody_identity(after) != _custody_identity(before)
    ):
        raise CorpusCompactionError(
            "identity_changed", "%s changed while read" % field
        )
    try:
        decoded = bytes(payload).decode("utf-8", errors="strict")
        value = json.loads(
            decoded,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_nonfinite_json_number,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CorpusCompactionError(
            "receipt_invalid", "%s is not strict UTF-8 JSON" % field
        ) from exc
    if not isinstance(value, dict):
        raise CorpusCompactionError(
            "receipt_invalid", "%s must contain one JSON object" % field
        )
    return value


def _directory_anchor(details: os.stat_result) -> Tuple[int, int, int, int]:
    """Bind a directory itself while allowing expected child-link changes."""

    return (
        int(details.st_dev),
        int(details.st_ino),
        int(details.st_uid),
        stat.S_IMODE(details.st_mode),
    )


def _duration_milliseconds(started: datetime, completed: datetime) -> int:
    if completed < started:
        raise CorpusCompactionError(
            "clock_invalid", "operation completion precedes its start"
        )
    started_ms = started.astimezone(timezone.utc).replace(
        microsecond=(started.microsecond // 1000) * 1000
    )
    completed_ms = completed.astimezone(timezone.utc).replace(
        microsecond=(completed.microsecond // 1000) * 1000
    )
    return int((completed_ms - started_ms).total_seconds() * 1000)


@contextmanager
def _session_operation_lease(
    session: Path, operation: str
) -> Iterable[os.stat_result]:
    """Serialize every public operation for one retained-custody directory.

    The O_EXCL lease is a sibling of the session so the exact three-entry
    retained layout remains closed.  The lease has no locator in its payload,
    is pinned by descriptor/path identity, and is removed exactly on exit.
    A pre-existing (including stale) lease fails closed.
    """

    if operation not in {
        "verify_compaction_session",
        "verify_compaction_clone_restore",
        "cleanup_compaction_session",
        "cleanup_compaction_restore_session",
    }:
        raise CorpusCompactionError("operation_invalid", "lease operation is invalid")
    session_before = _safe_private_directory(session, "leased session")
    parent = session.parent
    parent_before = _safe_private_directory(parent, "leased session parent")
    if int(parent_before.st_dev) != int(session_before.st_dev):
        raise CorpusCompactionError(
            "volume_mismatch", "session and lease parent must share one filesystem"
        )
    lease_name = ".hapa-corpus-compaction-lease-%x-%x.json" % (
        int(session_before.st_dev),
        int(session_before.st_ino),
    )
    lease_path = parent / lease_name
    lease_value = {
        "schema_version": OPERATION_LEASE_SCHEMA,
        "operation": operation,
        "path_disclosed": False,
        "created_at": _render_utc(_wall_clock_utc()),
    }
    payload = (canonical_json(lease_value) + "\n").encode("utf-8")
    if len(payload) > MAX_LEASE_BYTES:
        raise CorpusCompactionError("lease_invalid", "operation lease is too large")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = -1
    created_identity: Optional[Tuple[int, int, int]] = None
    lease_identity: Optional[Tuple[int, ...]] = None
    try:
        try:
            descriptor = os.open(str(lease_path), flags, 0o600)
        except FileExistsError as exc:
            raise CorpusCompactionError(
                "operation_in_progress",
                "another retained-session operation holds the exclusive lease",
            ) from exc
        opened = os.fstat(descriptor)
        created_identity = (int(opened.st_dev), int(opened.st_ino), int(opened.st_uid))
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise CorpusCompactionError("lease_invalid", "operation lease write stalled")
            offset += written
        os.fsync(descriptor)
        lease_identity = _custody_identity(os.fstat(descriptor))
        os.close(descriptor)
        descriptor = -1
        _fsync_directory(parent)
        if (
            _custody_identity(_safe_private_directory(session, "leased session"))
            != _custody_identity(session_before)
            or _directory_anchor(
                _safe_private_directory(parent, "leased session parent")
            )
            != _directory_anchor(parent_before)
        ):
            raise CorpusCompactionError(
                "identity_changed", "session custody changed while acquiring its lease"
            )
        yield session_before
    except OSError as exc:
        raise CorpusCompactionError(
            "lease_invalid", "operation lease could not be maintained"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if created_identity is not None:
            current = _safe_regular(lease_path, "operation lease")
            current_created_identity = (
                int(current.st_dev),
                int(current.st_ino),
                int(current.st_uid),
            )
            if (
                current_created_identity != created_identity
                or int(current.st_nlink) != 1
                or stat.S_IMODE(current.st_mode) != 0o600
            ):
                raise CorpusCompactionError(
                    "lease_cleanup_refused", "operation lease identity changed"
                )
            if lease_identity is not None:
                persisted = _read_bounded_json_regular(
                    lease_path,
                    maximum_bytes=MAX_LEASE_BYTES,
                    field="operation lease",
                )
                current = _safe_regular(lease_path, "operation lease")
                if (
                    persisted != lease_value
                    or _custody_identity(current) != lease_identity
                ):
                    raise CorpusCompactionError(
                        "lease_cleanup_refused", "operation lease custody changed"
                    )
            if (
                _directory_anchor(
                    _safe_private_directory(parent, "leased session parent")
                )
                != _directory_anchor(parent_before)
            ):
                raise CorpusCompactionError(
                    "lease_cleanup_refused", "operation lease parent identity changed"
                )
            lease_path.unlink()
            _fsync_directory(parent)


def _hash_regular(
    path: Path,
    *,
    expected: Optional[os.stat_result] = None,
    maximum_bytes: int = MAX_SOURCE_BYTES,
) -> Tuple[str, os.stat_result]:
    details = _safe_regular(path, path.name)
    if expected is not None and _identity(details) != _identity(expected):
        raise CorpusCompactionError("identity_changed", "%s identity changed" % path.name)
    if details.st_size > maximum_bytes:
        raise CorpusCompactionError(
            "source_bound_exceeded", "%s exceeds the explicit byte bound" % path.name
        )
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = -1
    digest = hashlib.sha256()
    observed = 0
    try:
        descriptor = os.open(str(path), flags)
        opened = os.fstat(descriptor)
        if _identity(opened) != _identity(details):
            raise CorpusCompactionError("identity_changed", "%s identity changed" % path.name)
        while True:
            block = os.read(descriptor, COPY_CHUNK_BYTES)
            if not block:
                break
            observed += len(block)
            if observed > maximum_bytes:
                raise CorpusCompactionError(
                    "source_bound_exceeded", "%s exceeds the explicit byte bound" % path.name
                )
            digest.update(block)
        after_open = os.fstat(descriptor)
    except OSError as exc:
        raise CorpusCompactionError("file_read_failed", "%s could not be read" % path.name) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    after = _safe_regular(path, path.name)
    if (
        observed != details.st_size
        or _identity(after_open) != _identity(details)
        or _identity(after) != _identity(details)
    ):
        raise CorpusCompactionError("identity_changed", "%s changed while read" % path.name)
    return digest.hexdigest(), after


def _fsync_regular(path: Path) -> None:
    details = _safe_regular(path, path.name)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = -1
    try:
        descriptor = os.open(str(path), flags)
        opened = os.fstat(descriptor)
        if _identity(opened) != _identity(details):
            raise CorpusCompactionError("identity_changed", "%s identity changed" % path.name)
        os.fsync(descriptor)
    except OSError as exc:
        raise CorpusCompactionError("fsync_failed", "%s could not be fsynced" % path.name) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = -1
    try:
        descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        os.fsync(descriptor)
    except OSError as exc:
        raise CorpusCompactionError("fsync_failed", "staging directory could not be fsynced") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _private_empty_file(path: Path) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = -1
    try:
        descriptor = os.open(str(path), flags, 0o600)
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
    except OSError as exc:
        raise CorpusCompactionError("artifact_create_failed", "staged artifact could not be created") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _copy_exact(source: Path, destination: Path, maximum_bytes: int) -> None:
    source_details = _safe_regular(source, source.name)
    if source_details.st_size > maximum_bytes:
        raise CorpusCompactionError("source_bound_exceeded", "copy source exceeds its byte bound")
    source_flags = os.O_RDONLY
    destination_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        source_flags |= os.O_NOFOLLOW
        destination_flags |= os.O_NOFOLLOW
    source_fd = destination_fd = -1
    copied = 0
    try:
        source_fd = os.open(str(source), source_flags)
        if _identity(os.fstat(source_fd)) != _identity(source_details):
            raise CorpusCompactionError("identity_changed", "copy source identity changed")
        destination_fd = os.open(str(destination), destination_flags, 0o600)
        os.fchmod(destination_fd, 0o600)
        while True:
            block = os.read(source_fd, COPY_CHUNK_BYTES)
            if not block:
                break
            copied += len(block)
            if copied > maximum_bytes:
                raise CorpusCompactionError("source_bound_exceeded", "copy exceeded its byte bound")
            view = memoryview(block)
            while view:
                written = os.write(destination_fd, view)
                view = view[written:]
        os.fsync(destination_fd)
        if _identity(os.fstat(source_fd)) != _identity(source_details):
            raise CorpusCompactionError("identity_changed", "copy source changed")
    except OSError as exc:
        raise CorpusCompactionError("copy_failed", "staged copy failed") from exc
    finally:
        if destination_fd >= 0:
            os.close(destination_fd)
        if source_fd >= 0:
            os.close(source_fd)
    if copied != source_details.st_size:
        raise CorpusCompactionError("copy_failed", "staged copy length does not match source")


def _open_readonly(path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30.0)
        connection.execute("PRAGMA query_only=ON")
        if int(connection.execute("PRAGMA query_only").fetchone()[0]) != 1:
            raise CorpusCompactionError("readonly_failed", "SQLite query-only mode was not set")
        return connection
    except sqlite3.Error as exc:
        raise CorpusCompactionError("database_invalid", "SQLite database is unreadable") from exc


def _sqlite_generation(connection: sqlite3.Connection) -> Dict[str, Any]:
    """Bind the logical generation visible to one persistent read-only observer."""

    try:
        data_version = int(connection.execute("PRAGMA data_version").fetchone()[0])
        schema_version = int(connection.execute("PRAGMA schema_version").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        freelist = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    except sqlite3.Error as exc:
        raise CorpusCompactionError(
            "source_generation_unreadable", "source SQLite generation is unreadable"
        ) from exc
    if (
        data_version < 0
        or schema_version < 0
        or user_version < 0
        or page_size <= 0
        or page_count <= 0
        or freelist < 0
        or freelist > page_count
    ):
        raise CorpusCompactionError(
            "source_generation_invalid", "source SQLite generation is invalid"
        )
    return {
        "data_version": data_version,
        "schema_version": schema_version,
        "user_version": user_version,
        "page_size_bytes": page_size,
        "page_count": page_count,
        "freelist_page_count": freelist,
        "logical_page_bytes": page_size * page_count,
        "journal_mode": journal_mode,
    }


def _sidecar_state(source: Path, suffix: str, maximum_bytes: int) -> Dict[str, Any]:
    path = Path(str(source) + suffix)
    try:
        details = path.lstat()
    except FileNotFoundError:
        return {
            "present": False,
            "logical_bytes": 0,
            "sha256": None,
            "content_custody": "not_present",
        }
    except OSError as exc:
        raise CorpusCompactionError(
            "sidecar_unavailable", "%s sidecar is unavailable" % suffix
        ) from exc
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        or stat.S_IMODE(details.st_mode) & 0o022
    ):
        raise CorpusCompactionError(
            "unsafe_sidecar", "%s sidecar is not an owned safe regular file" % suffix
        )
    if details.st_size > maximum_bytes:
        raise CorpusCompactionError(
            "sidecar_bound_exceeded", "%s sidecar exceeds the explicit bound" % suffix
        )
    if suffix == "-shm":
        return {
            "present": True,
            "logical_bytes": int(details.st_size),
            "sha256": None,
            "content_custody": "transient_lock_state_not_logical_content",
        }
    digest, verified = _hash_regular(
        path, expected=details, maximum_bytes=maximum_bytes
    )
    return {
        "present": True,
        "logical_bytes": int(verified.st_size),
        "sha256": digest,
        "content_custody": "hashed_logical_sidecar",
    }


def _source_sidecars(source: Path, maximum_bytes: int) -> Dict[str, Any]:
    state = {
        "wal": _sidecar_state(source, "-wal", maximum_bytes),
        "shm": _sidecar_state(source, "-shm", maximum_bytes),
        "journal": _sidecar_state(source, "-journal", maximum_bytes),
    }
    if state["journal"]["present"]:
        raise CorpusCompactionError(
            "source_transaction_active",
            "source rollback journal must be absent before online staging",
        )
    return state


def _phase_capacity_check(
    staging_root: Path,
    *,
    phase: str,
    allocation_bytes: int,
    reserve_bytes: int,
    expected_device: int,
    measured_at: datetime,
) -> Dict[str, Any]:
    if phase not in PHASE_NAMES:
        raise CorpusCompactionError("capacity_phase_invalid", "capacity phase is invalid")
    if allocation_bytes < 0 or reserve_bytes < 0:
        raise CorpusCompactionError("capacity_phase_invalid", "capacity phase bytes are invalid")
    details = _safe_private_directory(staging_root, "staging root")
    if int(details.st_dev) != expected_device:
        raise CorpusCompactionError(
            "volume_mismatch", "staging filesystem changed during compaction"
        )
    try:
        usage = _disk_usage(staging_root)
        total = int(usage.total)
        free = int(usage.free)
    except (OSError, TypeError, ValueError, AttributeError) as exc:
        raise CorpusCompactionError(
            "capacity_recheck_failed", "phase capacity could not be measured"
        ) from exc
    required = allocation_bytes + reserve_bytes
    if total <= 0 or free < 0 or free > total:
        raise CorpusCompactionError(
            "capacity_recheck_failed", "phase capacity measurement is invalid"
        )
    if free < required:
        raise CorpusCompactionError(
            "capacity_drift_blocked",
            "%s capacity no longer preserves its allocation and reserve" % phase,
        )
    return {
        "phase": phase,
        "measured_at": _render_utc(measured_at),
        "filesystem_device": expected_device,
        "volume_total_bytes": total,
        "immediately_free_bytes": free,
        "remaining_allocation_bytes": allocation_bytes,
        "untouched_reserve_bytes": reserve_bytes,
        "required_free_bytes": required,
        "passed": True,
    }


def _validate_corpus_metadata(
    connection: sqlite3.Connection, *, allow_supported_prior: bool
) -> Tuple[int, int, Tuple[Tuple[int, str, str], ...], int]:
    try:
        metadata = CorpusStore._metadata(connection)
        CorpusStore._validate_metadata(
            metadata, allow_supported_prior=allow_supported_prior
        )
        CorpusStore._validate_schema_digest(connection, metadata)
    except (CorpusError, sqlite3.Error) as exc:
        raise CorpusCompactionError(
            "schema_invalid", "corpus schema or migration custody is invalid"
        ) from exc
    if metadata[0] != CORPUS_APPLICATION_ID or metadata[1] not in {4, 5}:
        raise CorpusCompactionError(
            "schema_not_eligible", "only an owned corpus at schema v4 or v5 is eligible"
        )
    return metadata


def _encode_sql_value(value: Any) -> bytes:
    if value is None:
        return b"n"
    if isinstance(value, bool):
        return b"i" + str(int(value)).encode("ascii")
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii")
    if isinstance(value, float):
        return b"f" + struct.pack(">d", value)
    if isinstance(value, str):
        return b"t" + value.encode("utf-8")
    if isinstance(value, bytes):
        return b"b" + value
    raise CorpusCompactionError("content_invalid", "SQLite returned an unsupported value type")


def _digest_parts(digest: "hashlib._Hash", parts: Iterable[bytes]) -> None:
    for part in parts:
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _content_fingerprint(
    connection: sqlite3.Connection, maximum_rows: int
) -> Dict[str, Any]:
    tables = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name<>'schema_migrations' ORDER BY name"
        )
    ]
    digest = hashlib.sha256()
    table_receipts: List[Dict[str, Any]] = []
    total_rows = 0
    for table in tables:
        columns = list(connection.execute("PRAGMA table_info(%s)" % _quoted(table)))
        names = [str(row[1]) for row in columns]
        primary = [
            str(row[1])
            for row in sorted((row for row in columns if int(row[5]) > 0), key=lambda row: int(row[5]))
        ]
        if not names or not primary:
            raise CorpusCompactionError(
                "content_unbounded", "every corpus content table must have an ordered primary key"
            )
        table_digest = hashlib.sha256()
        _digest_parts(table_digest, [table.encode("utf-8")])
        query = "SELECT %s FROM %s ORDER BY %s" % (
            ",".join(_quoted(name) for name in names),
            _quoted(table),
            ",".join(_quoted(name) for name in primary),
        )
        row_count = 0
        cursor = connection.execute(query)
        while True:
            rows = cursor.fetchmany(1024)
            if not rows:
                break
            for row in rows:
                row_count += 1
                total_rows += 1
                if total_rows > maximum_rows:
                    raise CorpusCompactionError(
                        "content_bound_exceeded", "content parity row bound was exceeded"
                    )
                _digest_parts(table_digest, (_encode_sql_value(value) for value in row))
        table_hash = table_digest.hexdigest()
        _digest_parts(
            digest,
            [table.encode("utf-8"), str(row_count).encode("ascii"), table_hash.encode("ascii")],
        )
        table_receipts.append(
            {"table": table, "row_count": row_count, "content_sha256": table_hash}
        )
    return {
        "excluded_table": "schema_migrations",
        "table_count": len(table_receipts),
        "row_count": total_rows,
        "tables": table_receipts,
        "content_sha256": digest.hexdigest(),
    }


def _query_probe(connection: sqlite3.Connection) -> Dict[str, Any]:
    row = connection.execute(
        "SELECT qa_run_id,source_row_id,field_role "
        "FROM wikidict_namespace_quarantines "
        "ORDER BY qa_run_id,source_row_id,field_role LIMIT 1"
    ).fetchone()
    parameters: Tuple[Any, Any, Any] = (
        tuple(row) if row is not None else ("urn:hapa:none", "urn:hapa:none", "source")
    )
    query = (
        "SELECT namespace_quarantine_id FROM wikidict_namespace_quarantines AS fact "
        "INDEXED BY sqlite_autoindex_wikidict_namespace_quarantines_3 "
        "WHERE qa_run_id=? AND source_row_id=? AND field_role=?"
    )
    try:
        results = list(connection.execute(query, parameters))
        plan = [str(item[3]) for item in connection.execute("EXPLAIN QUERY PLAN " + query, parameters)]
    except sqlite3.Error as exc:
        raise CorpusCompactionError(
            "query_parity_failed", "the surviving namespace lookup index is unusable"
        ) from exc
    if not any("sqlite_autoindex_wikidict_namespace_quarantines_3" in item for item in plan):
        raise CorpusCompactionError(
            "query_parity_failed", "the accepted namespace lookup plan was not selected"
        )
    digest = hashlib.sha256()
    for result in results:
        _digest_parts(digest, (_encode_sql_value(value) for value in result))
    return {
        "contract": "namespace_unique_lookup_v1",
        "parameter_sha256": _sha256_json(list(parameters)),
        "result_row_count": len(results),
        "result_sha256": digest.hexdigest(),
        "accepted_index": "sqlite_autoindex_wikidict_namespace_quarantines_3",
        "plan": plan,
    }


def _database_report(
    path: Path, *, allow_supported_prior: bool, maximum_rows: int
) -> Dict[str, Any]:
    connection = _open_readonly(path)
    try:
        metadata = _validate_corpus_metadata(
            connection, allow_supported_prior=allow_supported_prior
        )
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise CorpusCompactionError("integrity_failed", "SQLite integrity_check failed")
        foreign = connection.execute("PRAGMA foreign_key_check").fetchone()
        if foreign is not None:
            raise CorpusCompactionError("foreign_key_failed", "SQLite foreign_key_check failed")
        content = _content_fingerprint(connection, maximum_rows)
        query = _query_probe(connection)
        indexes = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index' ORDER BY name"
            )
        }
        schema_digest = CorpusStore._schema_digest(connection)
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        freelist = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
    except sqlite3.Error as exc:
        raise CorpusCompactionError("database_invalid", "SQLite verification failed") from exc
    finally:
        connection.close()
    return {
        "application_id": metadata[0],
        "user_version": metadata[1],
        "migration_count": len(metadata[2]),
        "schema_sha256": schema_digest,
        "integrity_check": "ok",
        "foreign_key_violation_count": 0,
        "journal_mode": journal_mode,
        "page_size_bytes": page_size,
        "page_count": page_count,
        "freelist_page_count": freelist,
        "content": content,
        "query_probe": query,
        "duplicate_index_present": "wikidict_namespace_quarantines_run_row_idx" in indexes,
        "surviving_unique_index_present": "sqlite_autoindex_wikidict_namespace_quarantines_3" in indexes,
    }


def _online_backup_connection(
    source_connection: sqlite3.Connection, destination: Path
) -> None:
    _private_empty_file(destination)
    target_connection: Optional[sqlite3.Connection] = None
    try:
        _validate_corpus_metadata(source_connection, allow_supported_prior=True)
        target_connection = sqlite3.connect(str(destination), timeout=30.0)
        source_connection.backup(target_connection, pages=4096, sleep=0.01)
        target_connection.commit()
    except sqlite3.Error as exc:
        raise CorpusCompactionError("backup_failed", "online SQLite backup failed") from exc
    finally:
        if target_connection is not None:
            target_connection.close()
    _normalize_staged_snapshot(destination)
    os.chmod(str(destination), 0o600)
    _fsync_regular(destination)


def _normalize_staged_snapshot(path: Path) -> None:
    """Make an isolated snapshot self-contained without touching its source."""

    connection: Optional[sqlite3.Connection] = None
    try:
        connection = sqlite3.connect(str(path), timeout=30.0)
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint is None or int(checkpoint[0]) != 0:
            raise CorpusCompactionError(
                "snapshot_normalization_failed", "staged snapshot checkpoint was busy"
            )
        mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise CorpusCompactionError(
                "snapshot_normalization_failed", "staged snapshot could not leave WAL mode"
            )
        connection.commit()
    except sqlite3.Error as exc:
        raise CorpusCompactionError(
            "snapshot_normalization_failed", "staged snapshot normalization failed"
        ) from exc
    finally:
        if connection is not None:
            connection.close()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        try:
            details = sidecar.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
            raise CorpusCompactionError(
                "snapshot_normalization_failed", "staged snapshot sidecar is unsafe"
            )
        sidecar.unlink()
    _fsync_directory(path.parent)


def _immutable_snapshot(source: Path, destination: Path, maximum_bytes: int) -> None:
    def require_no_logical_sidecar_bytes() -> None:
        # A stable shared-memory lock file carries no database pages.  A
        # persistent read-only observer plus before/after generation, main-file,
        # and WAL custody checks make it safe to tolerate.  Any WAL or rollback
        # journal bytes still make a raw main-file copy ineligible.
        for suffix in ("-journal", "-wal"):
            sidecar = _sidecar_state(source, suffix, maximum_bytes)
            if sidecar["logical_bytes"] != 0:
                raise CorpusCompactionError(
                    "immutable_copy_unsafe",
                    "immutable copy requires no logical WAL or journal bytes",
                )

    require_no_logical_sidecar_bytes()
    _copy_exact(source, destination, maximum_bytes)
    require_no_logical_sidecar_bytes()
    _normalize_staged_snapshot(destination)
    _fsync_regular(destination)


def _capacity_gate(
    receipt: Mapping[str, Any],
    *,
    source_details: os.stat_result,
    staging_details: os.stat_result,
    source_generation: Mapping[str, Any],
    source_wal_bytes: int,
    backup_method: str,
    at: datetime,
) -> Dict[str, Any]:
    if not isinstance(receipt, Mapping) or not capacity_receipt_is_live(receipt, at=at):
        raise CorpusCompactionError(
            "capacity_receipt_invalid", "capacity receipt is invalid, expired, or not yet live"
        )
    required_integer_fields = (
        "volume_total_bytes",
        "immediately_free_bytes",
        "build_peak_bytes",
        "untouched_reserve_bytes",
        "filesystem_device",
    )
    for field in required_integer_fields:
        value = receipt.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CorpusCompactionError(
                "capacity_receipt_invalid", "capacity receipt field %s is invalid" % field
            )
    for field in ("important_usage_available_bytes", "estimated_reclaimable_bytes"):
        value = receipt.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise CorpusCompactionError(
                "capacity_receipt_invalid", "capacity receipt field %s is invalid" % field
            )
    if receipt.get("ok") is not True:
        raise CorpusCompactionError("capacity_blocked", "capacity receipt did not pass preflight")
    device = int(receipt["filesystem_device"])
    if device != source_details.st_dev or device != staging_details.st_dev:
        raise CorpusCompactionError(
            "volume_mismatch", "source, staging, and capacity receipt must name one filesystem"
        )
    immediate = int(receipt["immediately_free_bytes"])
    important = receipt.get("important_usage_available_bytes")
    available = max(immediate, int(important) if important is not None else 0)
    reserve = int(receipt["untouched_reserve_bytes"])
    logical_page_bytes = int(source_generation["logical_page_bytes"])
    logical_snapshot_bytes = max(int(source_details.st_size), logical_page_bytes)
    snapshot_upper_bound = logical_snapshot_bytes + source_wal_bytes
    staged_file_count = 3
    wal_growth_headroom = logical_snapshot_bytes if backup_method == "online_backup" else 0
    estimated_peak = snapshot_upper_bound * staged_file_count + wal_growth_headroom
    required_start = estimated_peak + reserve
    if immediate < reserve or available < required_start:
        raise CorpusCompactionError(
            "capacity_blocked",
            "live receipt does not cover staged snapshots, WAL headroom, and reserve",
        )
    return {
        "capacity_receipt_sha256": str(receipt["receipt_digest"]),
        "measured_at": str(receipt["measured_at"]),
        "expires_at": str(receipt["expires_at"]),
        "checked_at": _render_utc(at),
        "filesystem_device": device,
        "volume_total_bytes": int(receipt["volume_total_bytes"]),
        "immediately_free_bytes": immediate,
        "important_usage_available_bytes": important,
        "estimated_reclaimable_bytes": receipt.get("estimated_reclaimable_bytes"),
        "build_peak_bytes": int(receipt["build_peak_bytes"]),
        "untouched_reserve_bytes": reserve,
        "available_for_start_bytes": available,
        "source_main_bytes": int(source_details.st_size),
        "source_logical_page_bytes": logical_page_bytes,
        "source_wal_bytes": source_wal_bytes,
        "snapshot_upper_bound_bytes": snapshot_upper_bound,
        "staged_file_count_at_peak": staged_file_count,
        "wal_growth_headroom_bytes": wal_growth_headroom,
        "compaction_estimated_peak_bytes": estimated_peak,
        "compaction_required_start_bytes": required_start,
        "capacity_basis": (
            "important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        ),
        "live_at_trusted_wall_clock_and_same_volume": True,
    }


def _cleanup_failed_session(session: Path) -> None:
    try:
        if session.exists() and session.is_dir() and not session.is_symlink():
            shutil.rmtree(session)
            _fsync_directory(session.parent)
    except (OSError, CorpusCompactionError) as exc:
        raise CorpusCompactionError(
            "cleanup_failed", "failed staging artifacts could not be removed exactly"
        ) from exc


def _artifact_receipt(path: Path, maximum_bytes: int) -> Dict[str, Any]:
    digest, details = _hash_regular(path, maximum_bytes=maximum_bytes)
    mode = stat.S_IMODE(details.st_mode)
    if mode != 0o600:
        raise CorpusCompactionError("artifact_mode_invalid", "staged artifact must be mode 0600")
    return {
        "filename": path.name,
        "logical_bytes": int(details.st_size),
        "sha256": digest,
        "mode": "0600",
        "single_link_regular_file": True,
        "fsynced": True,
    }


def _require_keys(value: Any, keys: Iterable[str], field: str) -> Dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise CorpusCompactionError(
            "receipt_invalid", "%s has missing or unknown fields" % field
        )
    return value


def _receipt_integer(value: Any, field: str, *, positive: bool = False) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < (1 if positive else 0)
    ):
        raise CorpusCompactionError("receipt_invalid", "%s is invalid" % field)
    return value


def _validate_generation(value: Any, field: str) -> Dict[str, Any]:
    generation = _require_keys(
        value,
        {
            "data_version",
            "schema_version",
            "user_version",
            "page_size_bytes",
            "page_count",
            "freelist_page_count",
            "logical_page_bytes",
            "journal_mode",
        },
        field,
    )
    for key in ("data_version", "schema_version", "user_version", "freelist_page_count"):
        _receipt_integer(generation[key], "%s.%s" % (field, key))
    page_size = _receipt_integer(
        generation["page_size_bytes"], "%s.page_size_bytes" % field, positive=True
    )
    page_count = _receipt_integer(
        generation["page_count"], "%s.page_count" % field, positive=True
    )
    if generation["freelist_page_count"] > page_count:
        raise CorpusCompactionError("receipt_invalid", "%s freelist is invalid" % field)
    if generation["logical_page_bytes"] != page_size * page_count:
        raise CorpusCompactionError("receipt_invalid", "%s page arithmetic is invalid" % field)
    if generation["journal_mode"] not in {"delete", "wal"}:
        raise CorpusCompactionError("receipt_invalid", "%s journal mode is invalid" % field)
    return generation


def _validate_sidecar(value: Any, field: str, kind: str) -> Dict[str, Any]:
    sidecar = _require_keys(
        value,
        {"present", "logical_bytes", "sha256", "content_custody"},
        field,
    )
    size = _receipt_integer(sidecar["logical_bytes"], "%s.logical_bytes" % field)
    if sidecar["present"] is False:
        if size != 0 or sidecar["sha256"] is not None or sidecar["content_custody"] != "not_present":
            raise CorpusCompactionError("receipt_invalid", "%s absence is invalid" % field)
    elif sidecar["present"] is True and kind == "shm":
        if (
            sidecar["sha256"] is not None
            or sidecar["content_custody"] != "transient_lock_state_not_logical_content"
        ):
            raise CorpusCompactionError("receipt_invalid", "%s custody is invalid" % field)
    elif sidecar["present"] is True:
        if (
            not _is_digest(sidecar["sha256"])
            or sidecar["content_custody"] != "hashed_logical_sidecar"
        ):
            raise CorpusCompactionError("receipt_invalid", "%s custody is invalid" % field)
    else:
        raise CorpusCompactionError("receipt_invalid", "%s presence is invalid" % field)
    return sidecar


def _validate_database_report(value: Any, field: str) -> Dict[str, Any]:
    report = _require_keys(
        value,
        {
            "application_id",
            "user_version",
            "migration_count",
            "schema_sha256",
            "integrity_check",
            "foreign_key_violation_count",
            "journal_mode",
            "page_size_bytes",
            "page_count",
            "freelist_page_count",
            "content",
            "query_probe",
            "duplicate_index_present",
            "surviving_unique_index_present",
        },
        field,
    )
    if report["application_id"] != CORPUS_APPLICATION_ID:
        raise CorpusCompactionError("receipt_invalid", "%s ownership is invalid" % field)
    version = _receipt_integer(report["user_version"], "%s.user_version" % field, positive=True)
    if version not in {4, 5} or report["migration_count"] != version:
        raise CorpusCompactionError("receipt_invalid", "%s migration custody is invalid" % field)
    if not _is_digest(report["schema_sha256"]):
        raise CorpusCompactionError("receipt_invalid", "%s schema digest is invalid" % field)
    if report["integrity_check"] != "ok" or report["foreign_key_violation_count"] != 0:
        raise CorpusCompactionError("receipt_invalid", "%s database checks failed" % field)
    if report["journal_mode"] not in {"delete", "wal"}:
        raise CorpusCompactionError("receipt_invalid", "%s journal mode is invalid" % field)
    page_size = _receipt_integer(report["page_size_bytes"], "%s.page_size_bytes" % field, positive=True)
    page_count = _receipt_integer(report["page_count"], "%s.page_count" % field, positive=True)
    freelist = _receipt_integer(report["freelist_page_count"], "%s.freelist_page_count" % field)
    if freelist > page_count or page_size & (page_size - 1):
        raise CorpusCompactionError("receipt_invalid", "%s page accounting is invalid" % field)
    content = _require_keys(
        report["content"],
        {"excluded_table", "table_count", "row_count", "tables", "content_sha256"},
        "%s.content" % field,
    )
    if content["excluded_table"] != "schema_migrations" or not _is_digest(content["content_sha256"]):
        raise CorpusCompactionError("receipt_invalid", "%s content custody is invalid" % field)
    table_count = _receipt_integer(content["table_count"], "%s.table_count" % field)
    row_count = _receipt_integer(content["row_count"], "%s.row_count" % field)
    if not isinstance(content["tables"], list) or len(content["tables"]) != table_count:
        raise CorpusCompactionError("receipt_invalid", "%s table custody is invalid" % field)
    names: List[str] = []
    counted_rows = 0
    for index, item in enumerate(content["tables"]):
        table = _require_keys(
            item,
            {"table", "row_count", "content_sha256"},
            "%s.tables[%d]" % (field, index),
        )
        if not isinstance(table["table"], str) or not table["table"] or not _is_digest(table["content_sha256"]):
            raise CorpusCompactionError("receipt_invalid", "%s table receipt is invalid" % field)
        names.append(table["table"])
        counted_rows += _receipt_integer(table["row_count"], "%s table row count" % field)
    if names != sorted(set(names)) or counted_rows != row_count:
        raise CorpusCompactionError("receipt_invalid", "%s content totals are invalid" % field)
    query = _require_keys(
        report["query_probe"],
        {
            "contract",
            "parameter_sha256",
            "result_row_count",
            "result_sha256",
            "accepted_index",
            "plan",
        },
        "%s.query_probe" % field,
    )
    if (
        query["contract"] != "namespace_unique_lookup_v1"
        or not _is_digest(query["parameter_sha256"])
        or not _is_digest(query["result_sha256"])
        or query["accepted_index"] != "sqlite_autoindex_wikidict_namespace_quarantines_3"
        or not isinstance(query["plan"], list)
        or not query["plan"]
        or not all(isinstance(item, str) for item in query["plan"])
        or not any(query["accepted_index"] in item for item in query["plan"])
    ):
        raise CorpusCompactionError("receipt_invalid", "%s query custody is invalid" % field)
    _receipt_integer(query["result_row_count"], "%s query result count" % field)
    if (
        not isinstance(report["duplicate_index_present"], bool)
        or report["surviving_unique_index_present"] is not True
    ):
        raise CorpusCompactionError("receipt_invalid", "%s index custody is invalid" % field)
    return report


def validate_compaction_receipt(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Strictly validate a sealed compaction-stage receipt without locators."""

    if not isinstance(value, Mapping):
        raise CorpusCompactionError("receipt_invalid", "compaction receipt must be an object")
    receipt = json.loads(canonical_json(dict(value)))
    _require_keys(
        receipt,
        {
            "schema_version",
            "started_at",
            "completed_at",
            "source",
            "capacity",
            "workflow",
            "artifacts",
            "verification",
            "activation",
            "rollback",
            "cleanup",
            "claims",
            "receipt_sha256",
        },
        "receipt",
    )
    if receipt["schema_version"] != COMPACTION_RECEIPT_SCHEMA:
        raise CorpusCompactionError("receipt_invalid", "compaction receipt schema is invalid")
    if receipt["receipt_sha256"] != _receipt_digest(receipt):
        raise CorpusCompactionError("receipt_invalid", "compaction receipt digest is invalid")
    started = _utc_datetime(receipt["started_at"], "started_at")
    completed = _utc_datetime(receipt["completed_at"], "completed_at")
    if completed < started:
        raise CorpusCompactionError("receipt_invalid", "receipt completed before it started")

    source = _require_keys(
        receipt["source"],
        {
            "path_disclosed",
            "filesystem_device",
            "inode",
            "logical_bytes",
            "mode",
            "mtime_ns",
            "sha256",
            "opened_sqlite_uri_mode_ro",
            "query_only_verified",
            "bytes_and_identity_unchanged",
            "logical_state_unchanged_through_final_probe",
            "schema_version_before",
            "logical_state",
            "sidecar_custody",
        },
        "source",
    )
    if (
        source["path_disclosed"] is not False
        or source["mode"] != "0600"
        or not _is_digest(source["sha256"])
        or source["opened_sqlite_uri_mode_ro"] is not True
        or source["query_only_verified"] is not True
        or source["bytes_and_identity_unchanged"] is not True
        or source["logical_state_unchanged_through_final_probe"] is not True
        or source["schema_version_before"] not in {4, 5}
    ):
        raise CorpusCompactionError("receipt_invalid", "source custody proof is invalid")
    for key in ("filesystem_device", "inode", "logical_bytes"):
        _receipt_integer(source[key], "source.%s" % key, positive=True)
    _receipt_integer(source["mtime_ns"], "source.mtime_ns")
    logical_state = _require_keys(
        source["logical_state"],
        {
            "generation_before",
            "generation_after",
            "generation_unchanged",
            "rollback_content_sha256",
            "final_probe_content_sha256",
            "rollback_schema_sha256",
            "final_probe_schema_sha256",
            "final_probe_matches_rollback",
        },
        "source.logical_state",
    )
    generation_before = _validate_generation(
        logical_state["generation_before"], "source.logical_state.generation_before"
    )
    generation_after = _validate_generation(
        logical_state["generation_after"], "source.logical_state.generation_after"
    )
    if (
        generation_before != generation_after
        or logical_state["generation_unchanged"] is not True
        or logical_state["final_probe_matches_rollback"] is not True
        or logical_state["rollback_content_sha256"] != logical_state["final_probe_content_sha256"]
        or logical_state["rollback_schema_sha256"] != logical_state["final_probe_schema_sha256"]
        or not _is_digest(logical_state["rollback_content_sha256"])
        or not _is_digest(logical_state["rollback_schema_sha256"])
    ):
        raise CorpusCompactionError("receipt_invalid", "source logical custody is invalid")
    sidecar_custody = _require_keys(
        source["sidecar_custody"],
        {
            "before",
            "after",
            "wal_unchanged",
            "journal_absent_before_and_after",
            "shm_is_transient_not_logical_content",
        },
        "source.sidecar_custody",
    )
    sidecar_sets = []
    for boundary in ("before", "after"):
        sidecars = _require_keys(
            sidecar_custody[boundary], {"wal", "shm", "journal"},
            "source.sidecar_custody.%s" % boundary,
        )
        for kind in ("wal", "shm", "journal"):
            _validate_sidecar(
                sidecars[kind], "source.sidecar_custody.%s.%s" % (boundary, kind), kind
            )
        sidecar_sets.append(sidecars)
    if (
        sidecar_sets[0]["wal"] != sidecar_sets[1]["wal"]
        or sidecar_sets[0]["journal"]["present"] is not False
        or sidecar_sets[1]["journal"]["present"] is not False
        or sidecar_custody["wal_unchanged"] is not True
        or sidecar_custody["journal_absent_before_and_after"] is not True
        or sidecar_custody["shm_is_transient_not_logical_content"] is not True
    ):
        raise CorpusCompactionError("receipt_invalid", "source sidecar custody is invalid")

    workflow = _require_keys(
        receipt["workflow"],
        {
            "bounded_source_bytes",
            "bounded_content_rows",
            "backup_method",
            "consistent_rollback_snapshot",
            "source_final_logical_probe",
            "migration_applied_only_to_staged_copy",
            "activate_storage_optimization_flag",
            "vacuum_into_new_file",
            "production_path_mutated",
            "automatic_swap_available",
            "staging_root_fsynced_after_session_create",
            "retained_session_linkage_fsynced",
        },
        "workflow",
    )
    _receipt_integer(workflow["bounded_source_bytes"], "workflow.bounded_source_bytes", positive=True)
    _receipt_integer(workflow["bounded_content_rows"], "workflow.bounded_content_rows", positive=True)
    if workflow["backup_method"] not in {"online_backup", "immutable_copy"}:
        raise CorpusCompactionError("receipt_invalid", "workflow backup method is invalid")
    for key in (
        "consistent_rollback_snapshot",
        "source_final_logical_probe",
        "migration_applied_only_to_staged_copy",
        "activate_storage_optimization_flag",
        "vacuum_into_new_file",
        "staging_root_fsynced_after_session_create",
        "retained_session_linkage_fsynced",
    ):
        if workflow[key] is not True:
            raise CorpusCompactionError("receipt_invalid", "workflow truth is invalid")
    if workflow["production_path_mutated"] is not False or workflow["automatic_swap_available"] is not False:
        raise CorpusCompactionError("receipt_invalid", "workflow mutation boundary is invalid")

    capacity = _require_keys(
        receipt["capacity"],
        {
            "capacity_receipt_sha256",
            "measured_at",
            "expires_at",
            "checked_at",
            "filesystem_device",
            "volume_total_bytes",
            "immediately_free_bytes",
            "important_usage_available_bytes",
            "estimated_reclaimable_bytes",
            "build_peak_bytes",
            "untouched_reserve_bytes",
            "available_for_start_bytes",
            "source_main_bytes",
            "source_logical_page_bytes",
            "source_wal_bytes",
            "snapshot_upper_bound_bytes",
            "staged_file_count_at_peak",
            "wal_growth_headroom_bytes",
            "compaction_estimated_peak_bytes",
            "compaction_required_start_bytes",
            "capacity_basis",
            "live_at_trusted_wall_clock_and_same_volume",
            "phase_checks",
        },
        "capacity",
    )
    if not _is_digest(capacity["capacity_receipt_sha256"]):
        raise CorpusCompactionError("receipt_invalid", "capacity receipt digest is invalid")
    measured = _utc_datetime(capacity["measured_at"], "capacity.measured_at")
    expires = _utc_datetime(capacity["expires_at"], "capacity.expires_at")
    checked = _utc_datetime(capacity["checked_at"], "capacity.checked_at")
    if not (
        measured <= checked < expires
        and (expires - measured).total_seconds() <= CAPACITY_RECEIPT_TTL_SECONDS
        and started <= checked <= completed
    ):
        raise CorpusCompactionError("receipt_invalid", "capacity live window is invalid")
    integer_fields = (
        "filesystem_device",
        "immediately_free_bytes",
        "build_peak_bytes",
        "untouched_reserve_bytes",
        "available_for_start_bytes",
        "source_main_bytes",
        "source_logical_page_bytes",
        "source_wal_bytes",
        "snapshot_upper_bound_bytes",
        "staged_file_count_at_peak",
        "wal_growth_headroom_bytes",
        "compaction_estimated_peak_bytes",
        "compaction_required_start_bytes",
    )
    for key in integer_fields:
        _receipt_integer(capacity[key], "capacity.%s" % key)
    total = _receipt_integer(capacity["volume_total_bytes"], "capacity.volume_total_bytes", positive=True)
    if capacity["filesystem_device"] != source["filesystem_device"]:
        raise CorpusCompactionError("receipt_invalid", "capacity filesystem custody is invalid")
    immediate = capacity["immediately_free_bytes"]
    important = capacity["important_usage_available_bytes"]
    reclaimable = capacity["estimated_reclaimable_bytes"]
    if immediate > total:
        raise CorpusCompactionError("receipt_invalid", "capacity free bytes are invalid")
    if important is None:
        if reclaimable is not None or capacity["capacity_basis"] != "immediately_free_conservative_fallback":
            raise CorpusCompactionError("receipt_invalid", "capacity fallback basis is invalid")
        available = immediate
    else:
        _receipt_integer(important, "capacity.important_usage_available_bytes")
        _receipt_integer(reclaimable, "capacity.estimated_reclaimable_bytes")
        if important < immediate or important > total or reclaimable != important - immediate:
            raise CorpusCompactionError("receipt_invalid", "capacity reclaimable bytes are invalid")
        if capacity["capacity_basis"] != "important_usage_with_immediate_reserve":
            raise CorpusCompactionError("receipt_invalid", "capacity important-use basis is invalid")
        available = important
    logical_snapshot = max(capacity["source_main_bytes"], capacity["source_logical_page_bytes"])
    snapshot_upper = logical_snapshot + capacity["source_wal_bytes"]
    expected_headroom = logical_snapshot if workflow["backup_method"] == "online_backup" else 0
    peak = snapshot_upper * 3 + expected_headroom
    required = peak + capacity["untouched_reserve_bytes"]
    if (
        source["logical_bytes"] != capacity["source_main_bytes"]
        or generation_before["logical_page_bytes"] != capacity["source_logical_page_bytes"]
        or sidecar_sets[0]["wal"]["logical_bytes"] != capacity["source_wal_bytes"]
        or capacity["snapshot_upper_bound_bytes"] != snapshot_upper
        or capacity["staged_file_count_at_peak"] != 3
        or capacity["wal_growth_headroom_bytes"] != expected_headroom
        or capacity["compaction_estimated_peak_bytes"] != peak
        or capacity["compaction_required_start_bytes"] != required
        or capacity["available_for_start_bytes"] != available
        or immediate < capacity["untouched_reserve_bytes"]
        or available < required
        or capacity["live_at_trusted_wall_clock_and_same_volume"] is not True
    ):
        raise CorpusCompactionError("receipt_invalid", "capacity arithmetic or truth is invalid")
    if not isinstance(capacity["phase_checks"], list) or len(capacity["phase_checks"]) != 4:
        raise CorpusCompactionError("receipt_invalid", "capacity phase checks are incomplete")
    expected_allocations = (
        peak,
        snapshot_upper * 2 + expected_headroom,
        snapshot_upper + expected_headroom,
        snapshot_upper + expected_headroom,
    )
    for index, (phase, allocation) in enumerate(
        zip(capacity["phase_checks"], expected_allocations)
    ):
        phase = _require_keys(
            phase,
            {
                "phase",
                "measured_at",
                "filesystem_device",
                "volume_total_bytes",
                "immediately_free_bytes",
                "remaining_allocation_bytes",
                "untouched_reserve_bytes",
                "required_free_bytes",
                "passed",
            },
            "capacity.phase_checks[%d]" % index,
        )
        phase_time = _utc_datetime(phase["measured_at"], "capacity phase measured_at")
        for key in (
            "filesystem_device",
            "volume_total_bytes",
            "immediately_free_bytes",
            "remaining_allocation_bytes",
            "untouched_reserve_bytes",
            "required_free_bytes",
        ):
            _receipt_integer(phase[key], "capacity phase %s" % key)
        if (
            phase["phase"] != PHASE_NAMES[index]
            or not started <= phase_time <= completed
            or phase["filesystem_device"] != source["filesystem_device"]
            or phase["volume_total_bytes"] != total
            or phase["immediately_free_bytes"] > total
            or phase["remaining_allocation_bytes"] != allocation
            or phase["untouched_reserve_bytes"] != capacity["untouched_reserve_bytes"]
            or phase["required_free_bytes"] != allocation + capacity["untouched_reserve_bytes"]
            or phase["immediately_free_bytes"] < phase["required_free_bytes"]
            or phase["passed"] is not True
        ):
            raise CorpusCompactionError("receipt_invalid", "capacity phase truth is invalid")

    artifacts = _require_keys(receipt["artifacts"], {"rollback", "candidate"}, "artifacts")
    for name, expected in (("rollback", ROLLBACK_NAME), ("candidate", CANDIDATE_NAME)):
        item = _require_keys(
            artifacts[name],
            {"filename", "logical_bytes", "sha256", "mode", "single_link_regular_file", "fsynced"},
            "artifacts.%s" % name,
        )
        if (
            item["filename"] != expected
            or item["mode"] != "0600"
            or item["single_link_regular_file"] is not True
            or item["fsynced"] is not True
            or not _is_digest(item["sha256"])
            or _receipt_integer(item["logical_bytes"], "artifact bytes", positive=True) > snapshot_upper
        ):
            raise CorpusCompactionError("receipt_invalid", "artifact receipt is invalid")

    verification = _require_keys(
        receipt["verification"],
        {
            "rollback",
            "migrated_stage",
            "candidate",
            "source_final_probe",
            "content_parity",
            "query_parity",
            "source_logical_state_unchanged",
            "schema_change_limited_to_operator_gated_v5",
        },
        "verification",
    )
    rollback_report = _validate_database_report(verification["rollback"], "verification.rollback")
    migrated_report = _validate_database_report(verification["migrated_stage"], "verification.migrated_stage")
    candidate_report = _validate_database_report(verification["candidate"], "verification.candidate")
    final_report = _validate_database_report(verification["source_final_probe"], "verification.source_final_probe")
    if rollback_report != final_report:
        raise CorpusCompactionError("receipt_invalid", "source final logical probe does not match")
    if rollback_report["user_version"] != source["schema_version_before"]:
        raise CorpusCompactionError("receipt_invalid", "source schema custody does not match")
    if rollback_report["user_version"] == 4 and rollback_report["duplicate_index_present"] is not True:
        raise CorpusCompactionError("receipt_invalid", "v4 rollback is missing its duplicate index")
    if (
        migrated_report["user_version"] != 5
        or candidate_report["user_version"] != 5
        or migrated_report["duplicate_index_present"] is not False
        or candidate_report["duplicate_index_present"] is not False
        or migrated_report["schema_sha256"] != candidate_report["schema_sha256"]
    ):
        raise CorpusCompactionError("receipt_invalid", "staged v5 schema custody is invalid")
    reports = (rollback_report, migrated_report, candidate_report, final_report)
    if len({item["content"]["content_sha256"] for item in reports}) != 1:
        raise CorpusCompactionError("receipt_invalid", "content parity is not proven")
    if len({item["query_probe"]["result_sha256"] for item in reports}) != 1:
        raise CorpusCompactionError("receipt_invalid", "query parity is not proven")
    if (
        logical_state["rollback_content_sha256"] != rollback_report["content"]["content_sha256"]
        or logical_state["rollback_schema_sha256"] != rollback_report["schema_sha256"]
        or any(
            verification[key] is not True
            for key in (
                "content_parity",
                "query_parity",
                "source_logical_state_unchanged",
                "schema_change_limited_to_operator_gated_v5",
            )
        )
    ):
        raise CorpusCompactionError("receipt_invalid", "verification truth is invalid")

    activation = _require_keys(
        receipt["activation"],
        {"status", "executed", "atomic_primitive", "preconditions", "operator_steps"},
        "activation",
    )
    if (
        activation["status"] != "operator_required_not_executed"
        or activation["executed"] is not False
        or activation["atomic_primitive"] != "os.replace candidate onto canonical path on the same filesystem"
        or activation["preconditions"] != list(ACTIVATION_PRECONDITIONS)
        or activation["operator_steps"] != list(ACTIVATION_STEPS)
    ):
        raise CorpusCompactionError("receipt_invalid", "activation boundary is invalid")
    rollback_plan = _require_keys(receipt["rollback"], {"retained", "artifact", "procedure"}, "rollback")
    if (
        rollback_plan["retained"] is not True
        or rollback_plan["artifact"] != ROLLBACK_NAME
        or rollback_plan["procedure"] != list(ROLLBACK_PROCEDURE)
    ):
        raise CorpusCompactionError("receipt_invalid", "rollback boundary is invalid")
    cleanup = _require_keys(
        receipt["cleanup"],
        {
            "automatic_on_failure",
            "success_is_retained_until_operator_decision",
            "exact_names",
            "refuse_unknown_session_entries",
            "cleanup_api",
        },
        "cleanup",
    )
    if cleanup != {
        "automatic_on_failure": True,
        "success_is_retained_until_operator_decision": True,
        "exact_names": [CANDIDATE_NAME, ROLLBACK_NAME, RECEIPT_NAME],
        "refuse_unknown_session_entries": True,
        "cleanup_api": "cleanup_compaction_session",
    }:
        raise CorpusCompactionError("receipt_invalid", "cleanup boundary is invalid")
    claims = _require_keys(
        receipt["claims"],
        {
            "logical_file_bytes_measured",
            "logical_sqlite_state_bound",
            "allocated_file_blocks_measured",
            "apfs_unique_extent_bytes",
            "apfs_unique_extent_status",
            "candidate_is_not_activated",
            "production_corpus_mutated",
        },
        "claims",
    )
    if claims != {
        "logical_file_bytes_measured": True,
        "logical_sqlite_state_bound": True,
        "allocated_file_blocks_measured": False,
        "apfs_unique_extent_bytes": None,
        "apfs_unique_extent_status": "not_measured_not_claimed",
        "candidate_is_not_activated": True,
        "production_corpus_mutated": False,
    }:
        raise CorpusCompactionError("receipt_invalid", "measurement claims are invalid")
    return receipt


def stage_corpus_compaction(
    source_database: Union[str, Path],
    staging_root: Union[str, Path],
    capacity_receipt: Mapping[str, Any],
    *,
    backup_method: str = "online_backup",
    completed_at: Optional[str] = None,
    maximum_source_bytes: int = MAX_SOURCE_BYTES,
    maximum_content_rows: int = MAX_CONTENT_ROWS,
) -> Dict[str, Any]:
    """Build and verify a compact candidate without activating it.

    ``backup_method`` is either ``online_backup`` (with explicit WAL-growth
    headroom) or ``immutable_copy`` (only with zero logical WAL/journal bytes;
    a stable transient SHM is permitted and bound before/after).
    The returned locator fields are deliberately outside the sealed receipt.
    """

    if completed_at is not None:
        raise CorpusCompactionError(
            "caller_timestamp_prohibited",
            "caller-supplied timestamps cannot authorize or backdate compaction",
        )
    if backup_method not in {"online_backup", "immutable_copy"}:
        raise CorpusCompactionError("backup_method_invalid", "backup method is unsupported")
    for value, field in (
        (maximum_source_bytes, "maximum_source_bytes"),
        (maximum_content_rows, "maximum_content_rows"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise CorpusCompactionError("bound_invalid", "%s must be a positive integer" % field)
    operation_started = _wall_clock_utc()
    source = _absolute_real(source_database, "source database")
    stage_root = _absolute_real(staging_root, "staging root")
    source_details = _safe_regular(source, "source database")
    stage_details = _safe_private_directory(stage_root, "staging root")
    if stat.S_IMODE(source_details.st_mode) != 0o600:
        raise CorpusCompactionError(
            "unsafe_path", "source database must retain Hapa owner-only mode 0600"
        )
    if source_details.st_size <= len(_SQLITE_HEADER) or source_details.st_size > maximum_source_bytes:
        raise CorpusCompactionError("source_bound_exceeded", "source database size is ineligible")
    if _inside(source, stage_root):
        raise CorpusCompactionError("unsafe_path", "source database cannot be inside staging root")
    source_observer: Optional[sqlite3.Connection] = None
    session: Optional[Path] = None
    try:
        source_observer = _open_readonly(source)
        _validate_corpus_metadata(source_observer, allow_supported_prior=True)
        generation_before = _sqlite_generation(source_observer)
        sidecars_before = _source_sidecars(source, maximum_source_bytes)
        source_sha, source_after_hash = _hash_regular(
            source, expected=source_details, maximum_bytes=maximum_source_bytes
        )
        capacity_checked_at = _wall_clock_utc()
        capacity = _capacity_gate(
            capacity_receipt,
            source_details=source_details,
            staging_details=stage_details,
            source_generation=generation_before,
            source_wal_bytes=int(sidecars_before["wal"]["logical_bytes"]),
            backup_method=backup_method,
            at=capacity_checked_at,
        )
        session = Path(
            tempfile.mkdtemp(prefix=".hapa-corpus-compaction-", dir=str(stage_root))
        )
        os.chmod(str(session), 0o700)
        _fsync_directory(stage_root)
        rollback_path = session / ROLLBACK_NAME
        candidate_path = session / CANDIDATE_NAME
        final_probe_path = session / FINAL_PROBE_NAME
        receipt_path = session / RECEIPT_NAME
        staged_state = session / "staged-state"
        upper_bound = int(capacity["snapshot_upper_bound_bytes"])
        wal_headroom = int(capacity["wal_growth_headroom_bytes"])
        reserve = int(capacity["untouched_reserve_bytes"])
        phase_checks: List[Dict[str, Any]] = []
        phase_checks.append(
            _phase_capacity_check(
                stage_root,
                phase="rollback_snapshot",
                allocation_bytes=int(capacity["compaction_estimated_peak_bytes"]),
                reserve_bytes=reserve,
                expected_device=int(stage_details.st_dev),
                measured_at=_wall_clock_utc(),
            )
        )
        if backup_method == "online_backup":
            _online_backup_connection(source_observer, rollback_path)
        else:
            _immutable_snapshot(source, rollback_path, maximum_source_bytes)
        rollback_report = _database_report(
            rollback_path,
            allow_supported_prior=True,
            maximum_rows=maximum_content_rows,
        )
        phase_checks.append(
            _phase_capacity_check(
                stage_root,
                phase="staged_copy",
                allocation_bytes=upper_bound * 2 + wal_headroom,
                reserve_bytes=reserve,
                expected_device=int(stage_details.st_dev),
                measured_at=_wall_clock_utc(),
            )
        )
        staged_corpus = staged_state / "corpus"
        staged_corpus.mkdir(mode=0o700, parents=True)
        os.chmod(str(staged_state), 0o700)
        os.chmod(str(staged_corpus), 0o700)
        staged_database = staged_corpus / CORPUS_DATABASE_NAME
        _copy_exact(rollback_path, staged_database, maximum_source_bytes)
        staged_store = CorpusStore(staged_state, activate_storage_optimization=True)
        staged_store.close()
        stage_connection: Optional[sqlite3.Connection] = None
        try:
            stage_connection = sqlite3.connect(str(staged_database), timeout=30.0)
            checkpoint = stage_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint is None or int(checkpoint[0]) != 0:
                raise CorpusCompactionError(
                    "stage_checkpoint_failed", "staged WAL checkpoint was busy"
                )
            mode = stage_connection.execute("PRAGMA journal_mode=DELETE").fetchone()
            if mode is None or str(mode[0]).lower() != "delete":
                raise CorpusCompactionError(
                    "stage_checkpoint_failed", "staged database could not leave WAL mode"
                )
        except sqlite3.Error as exc:
            raise CorpusCompactionError(
                "stage_checkpoint_failed", "staged database checkpoint failed"
            ) from exc
        finally:
            if stage_connection is not None:
                stage_connection.close()
        migrated_report = _database_report(
            staged_database,
            allow_supported_prior=False,
            maximum_rows=maximum_content_rows,
        )
        if migrated_report["user_version"] != CORPUS_SCHEMA_VERSION:
            raise CorpusCompactionError("migration_failed", "staged database did not reach v5")
        if migrated_report["duplicate_index_present"]:
            raise CorpusCompactionError("migration_failed", "duplicate index survived v5")
        if not migrated_report["surviving_unique_index_present"]:
            raise CorpusCompactionError("migration_failed", "surviving unique index is absent")
        phase_checks.append(
            _phase_capacity_check(
                stage_root,
                phase="vacuum_candidate",
                allocation_bytes=upper_bound + wal_headroom,
                reserve_bytes=reserve,
                expected_device=int(stage_details.st_dev),
                measured_at=_wall_clock_utc(),
            )
        )
        vacuum_connection: Optional[sqlite3.Connection] = None
        try:
            vacuum_connection = sqlite3.connect(str(staged_database), timeout=30.0)
            vacuum_connection.execute("VACUUM INTO ?", (str(candidate_path),))
        except sqlite3.Error as exc:
            raise CorpusCompactionError("vacuum_failed", "VACUUM INTO failed") from exc
        finally:
            if vacuum_connection is not None:
                vacuum_connection.close()
        os.chmod(str(candidate_path), 0o600)
        _fsync_regular(candidate_path)
        candidate_report = _database_report(
            candidate_path,
            allow_supported_prior=False,
            maximum_rows=maximum_content_rows,
        )
        reports = (rollback_report, migrated_report, candidate_report)
        if len({report["content"]["content_sha256"] for report in reports}) != 1:
            raise CorpusCompactionError("content_parity_failed", "content parity failed")
        if len({report["query_probe"]["result_sha256"] for report in reports}) != 1:
            raise CorpusCompactionError("query_parity_failed", "query parity failed")
        shutil.rmtree(staged_state)
        _fsync_directory(session)
        phase_checks.append(
            _phase_capacity_check(
                stage_root,
                phase="source_final_probe",
                allocation_bytes=upper_bound + wal_headroom,
                reserve_bytes=reserve,
                expected_device=int(stage_details.st_dev),
                measured_at=_wall_clock_utc(),
            )
        )
        if backup_method == "online_backup":
            _online_backup_connection(source_observer, final_probe_path)
        else:
            _immutable_snapshot(source, final_probe_path, maximum_source_bytes)
        final_probe_report = _database_report(
            final_probe_path,
            allow_supported_prior=True,
            maximum_rows=maximum_content_rows,
        )
        generation_after_backup = _sqlite_generation(source_observer)
        source_final_sha, source_final = _hash_regular(
            source, expected=source_after_hash, maximum_bytes=maximum_source_bytes
        )
        sidecars_after = _source_sidecars(source, maximum_source_bytes)
        generation_final = _sqlite_generation(source_observer)
        main_unchanged = (
            source_final_sha == source_sha
            and _identity(source_final) == _identity(source_details)
        )
        generation_unchanged = (
            generation_before == generation_after_backup == generation_final
        )
        wal_unchanged = sidecars_before["wal"] == sidecars_after["wal"]
        logical_snapshot_unchanged = rollback_report == final_probe_report
        if not (
            main_unchanged
            and generation_unchanged
            and wal_unchanged
            and logical_snapshot_unchanged
        ):
            raise CorpusCompactionError(
                "source_logical_state_changed",
                "source main/WAL generation or logical snapshot changed during staging",
            )
        final_probe_path.unlink()
        _fsync_directory(session)
        rollback_artifact = _artifact_receipt(rollback_path, maximum_source_bytes)
        candidate_artifact = _artifact_receipt(candidate_path, maximum_source_bytes)
        capacity["phase_checks"] = phase_checks
        operation_finished = _wall_clock_utc()
        receipt: Dict[str, Any] = {
            "schema_version": COMPACTION_RECEIPT_SCHEMA,
            "started_at": _render_utc(operation_started),
            "completed_at": _render_utc(operation_finished),
            "source": {
                "path_disclosed": False,
                "filesystem_device": int(source_details.st_dev),
                "inode": int(source_details.st_ino),
                "logical_bytes": int(source_details.st_size),
                "mode": "%04o" % stat.S_IMODE(source_details.st_mode),
                "mtime_ns": int(source_details.st_mtime_ns),
                "sha256": source_sha,
                "opened_sqlite_uri_mode_ro": True,
                "query_only_verified": True,
                "bytes_and_identity_unchanged": True,
                "logical_state_unchanged_through_final_probe": True,
                "schema_version_before": rollback_report["user_version"],
                "logical_state": {
                    "generation_before": generation_before,
                    "generation_after": generation_final,
                    "generation_unchanged": True,
                    "rollback_content_sha256": rollback_report["content"]["content_sha256"],
                    "final_probe_content_sha256": final_probe_report["content"]["content_sha256"],
                    "rollback_schema_sha256": rollback_report["schema_sha256"],
                    "final_probe_schema_sha256": final_probe_report["schema_sha256"],
                    "final_probe_matches_rollback": True,
                },
                "sidecar_custody": {
                    "before": sidecars_before,
                    "after": sidecars_after,
                    "wal_unchanged": True,
                    "journal_absent_before_and_after": True,
                    "shm_is_transient_not_logical_content": True,
                },
            },
            "capacity": capacity,
            "workflow": {
                "bounded_source_bytes": maximum_source_bytes,
                "bounded_content_rows": maximum_content_rows,
                "backup_method": backup_method,
                "consistent_rollback_snapshot": True,
                "source_final_logical_probe": True,
                "migration_applied_only_to_staged_copy": True,
                "activate_storage_optimization_flag": True,
                "vacuum_into_new_file": True,
                "production_path_mutated": False,
                "automatic_swap_available": False,
                "staging_root_fsynced_after_session_create": True,
                "retained_session_linkage_fsynced": True,
            },
            "artifacts": {"rollback": rollback_artifact, "candidate": candidate_artifact},
            "verification": {
                "rollback": rollback_report,
                "migrated_stage": migrated_report,
                "candidate": candidate_report,
                "source_final_probe": final_probe_report,
                "content_parity": True,
                "query_parity": True,
                "source_logical_state_unchanged": True,
                "schema_change_limited_to_operator_gated_v5": True,
            },
            "activation": {
                "status": "operator_required_not_executed",
                "executed": False,
                "atomic_primitive": "os.replace candidate onto canonical path on the same filesystem",
                "preconditions": list(ACTIVATION_PRECONDITIONS),
                "operator_steps": list(ACTIVATION_STEPS),
            },
            "rollback": {
                "retained": True,
                "artifact": ROLLBACK_NAME,
                "procedure": list(ROLLBACK_PROCEDURE),
            },
            "cleanup": {
                "automatic_on_failure": True,
                "success_is_retained_until_operator_decision": True,
                "exact_names": [CANDIDATE_NAME, ROLLBACK_NAME, RECEIPT_NAME],
                "refuse_unknown_session_entries": True,
                "cleanup_api": "cleanup_compaction_session",
            },
            "claims": {
                "logical_file_bytes_measured": True,
                "logical_sqlite_state_bound": True,
                "allocated_file_blocks_measured": False,
                "apfs_unique_extent_bytes": None,
                "apfs_unique_extent_status": "not_measured_not_claimed",
                "candidate_is_not_activated": True,
                "production_corpus_mutated": False,
            },
        }
        receipt["receipt_sha256"] = _receipt_digest(receipt)
        validate_compaction_receipt(receipt)
        payload = (canonical_json(receipt) + "\n").encode("utf-8")
        if len(payload) > MAX_RECEIPT_BYTES:
            raise CorpusCompactionError("receipt_too_large", "compaction receipt exceeded its bound")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(str(receipt_path), flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            offset = 0
            while offset < len(payload):
                offset += os.write(descriptor, payload[offset:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _fsync_directory(session)
        _fsync_directory(stage_root)
        return {
            "receipt": receipt,
            "session_directory": str(session),
            "artifact_paths": {
                "rollback": str(rollback_path),
                "candidate": str(candidate_path),
                "receipt": str(receipt_path),
            },
        }
    except Exception as exc:
        if session is not None:
            try:
                _cleanup_failed_session(session)
            except CorpusCompactionError as cleanup_exc:
                raise cleanup_exc from exc
        if isinstance(exc, CorpusCompactionError):
            raise
        if isinstance(exc, CorpusError):
            raise CorpusCompactionError("migration_failed", "staged migration failed") from exc
        raise CorpusCompactionError(
            "stage_failed", "compaction staging failed: %s" % exc.__class__.__name__
        ) from exc
    finally:
        if source_observer is not None:
            source_observer.close()


def validate_compaction_session_verification(
    value: Mapping[str, Any]
) -> Dict[str, Any]:
    """Strictly validate one locator-free retained-session verification."""

    verification = _require_keys(
        value,
        {
            "schema_version",
            "started_at",
            "completed_at",
            "duration_milliseconds",
            "compaction_receipt_sha256",
            "session_path_disclosed",
            "verifier_source_accessed",
            "verifier_production_write_attempted",
            "activation_state_checked",
            "receipt_activation_status",
            "cooperative_source_session_operation_lease_held",
            "noncooperative_same_owner_mutation_excluded",
            "exact_closed_session_layout",
            "artifacts",
            "content_parity",
            "query_parity",
            "verification_sha256",
        },
        "compaction session verification",
    )
    if verification["schema_version"] != SESSION_VERIFICATION_SCHEMA:
        raise CorpusCompactionError(
            "verification_invalid", "session verification schema is invalid"
        )
    started = _utc_datetime(verification["started_at"], "verification.started_at")
    completed = _utc_datetime(
        verification["completed_at"], "verification.completed_at"
    )
    _receipt_integer(
        verification["duration_milliseconds"],
        "verification.duration_milliseconds",
    )
    if verification["duration_milliseconds"] != _duration_milliseconds(
        started, completed
    ):
        raise CorpusCompactionError(
            "verification_invalid", "session verification duration is invalid"
        )
    if (
        not _is_digest(verification["compaction_receipt_sha256"])
        or verification["session_path_disclosed"] is not False
        or verification["verifier_source_accessed"] is not False
        or verification["verifier_production_write_attempted"] is not False
        or verification["activation_state_checked"] is not False
        or verification["receipt_activation_status"]
        != "operator_required_not_executed"
        or verification["cooperative_source_session_operation_lease_held"] is not True
        or verification["noncooperative_same_owner_mutation_excluded"] is not False
        or verification["exact_closed_session_layout"] is not True
        or verification["content_parity"] is not True
        or verification["query_parity"] is not True
        or verification["verification_sha256"]
        != _sha256_json(
            {
                key: item
                for key, item in verification.items()
                if key != "verification_sha256"
            }
        )
    ):
        raise CorpusCompactionError(
            "verification_invalid", "session verification truth is invalid"
        )
    artifacts = _require_keys(
        verification["artifacts"], {"rollback", "candidate"}, "verified artifacts"
    )
    artifact_keys = {
        "logical_bytes",
        "sha256",
        "mode",
        "single_link_regular_file",
        "filesystem_device",
        "boundary_identity_and_digest_match",
        "integrity_check",
        "foreign_key_violation_count",
        "user_version",
        "content_sha256",
        "query_sha256",
    }
    for kind in ("rollback", "candidate"):
        artifact = _require_keys(
            artifacts[kind], artifact_keys, "verified %s artifact" % kind
        )
        _receipt_integer(
            artifact["logical_bytes"], "%s.logical_bytes" % kind, positive=True
        )
        _receipt_integer(artifact["filesystem_device"], "%s.filesystem_device" % kind)
        _receipt_integer(
            artifact["foreign_key_violation_count"],
            "%s.foreign_key_violation_count" % kind,
        )
        _receipt_integer(artifact["user_version"], "%s.user_version" % kind)
        if (
            not _is_digest(artifact["sha256"])
            or not _is_digest(artifact["content_sha256"])
            or not _is_digest(artifact["query_sha256"])
            or artifact["mode"] != "0600"
            or artifact["single_link_regular_file"] is not True
            or artifact["boundary_identity_and_digest_match"] is not True
            or artifact["integrity_check"] != "ok"
            or artifact["foreign_key_violation_count"] != 0
        ):
            raise CorpusCompactionError(
                "verification_invalid", "verified artifact truth is invalid"
            )
    if (
        artifacts["rollback"]["content_sha256"]
        != artifacts["candidate"]["content_sha256"]
        or artifacts["rollback"]["query_sha256"]
        != artifacts["candidate"]["query_sha256"]
    ):
        raise CorpusCompactionError(
            "verification_invalid", "verified artifact parity is invalid"
        )
    return verification


def _verify_compaction_session_under_lease(
    session: Path,
    session_initial: os.stat_result,
    *,
    started: datetime,
) -> Dict[str, Any]:
    allowed = {ROLLBACK_NAME, CANDIDATE_NAME, RECEIPT_NAME}
    if {child.name for child in session.iterdir()} != allowed:
        raise CorpusCompactionError(
            "session_verification_failed",
            "session must contain the exact retained custody entries",
        )
    initial: Dict[str, os.stat_result] = {
        RECEIPT_NAME: _safe_regular(session / RECEIPT_NAME, RECEIPT_NAME),
        ROLLBACK_NAME: _safe_regular(session / ROLLBACK_NAME, ROLLBACK_NAME),
        CANDIDATE_NAME: _safe_regular(session / CANDIDATE_NAME, CANDIDATE_NAME),
    }
    for name, details in initial.items():
        if (
            stat.S_IMODE(details.st_mode) != 0o600
            or int(details.st_dev) != int(session_initial.st_dev)
            or (name == RECEIPT_NAME and details.st_size > MAX_RECEIPT_BYTES)
        ):
            raise CorpusCompactionError(
                "session_verification_failed", "%s custody is invalid" % name
            )
    receipt_path = session / RECEIPT_NAME
    persisted = _read_bounded_json_regular(
        receipt_path,
        maximum_bytes=MAX_RECEIPT_BYTES,
        field="persisted compaction receipt",
    )
    if (
        _custody_identity(_safe_regular(receipt_path, RECEIPT_NAME))
        != _custody_identity(initial[RECEIPT_NAME])
    ):
        raise CorpusCompactionError(
            "identity_changed", "compaction receipt changed after its initial pin"
        )
    sealed = validate_compaction_receipt(persisted)
    reports: Dict[str, Dict[str, Any]] = {}
    artifacts: Dict[str, Dict[str, Any]] = {}
    maximum_rows = int(sealed["workflow"]["bounded_content_rows"])
    maximum_bytes = int(sealed["workflow"]["bounded_source_bytes"])
    for kind, allow_supported_prior in (("rollback", True), ("candidate", False)):
        expected = sealed["artifacts"][kind]
        name = str(expected["filename"])
        path = session / name
        before = initial[name]
        if int(before.st_size) != int(expected["logical_bytes"]):
            raise CorpusCompactionError(
                "session_verification_failed", "%s artifact size is invalid" % kind
            )
        report = _database_report(
            path,
            allow_supported_prior=allow_supported_prior,
            maximum_rows=maximum_rows,
        )
        digest, after = _hash_regular(
            path,
            expected=before,
            maximum_bytes=maximum_bytes,
        )
        if (
            digest != expected["sha256"]
            or _custody_identity(after) != _custody_identity(before)
            or report != sealed["verification"][kind]
        ):
            raise CorpusCompactionError(
                "session_verification_failed", "%s artifact verification failed" % kind
            )
        reports[kind] = report
        artifacts[kind] = {
            "logical_bytes": int(after.st_size),
            "sha256": digest,
            "mode": "0600",
            "single_link_regular_file": True,
            "filesystem_device": int(after.st_dev),
            "boundary_identity_and_digest_match": True,
            "integrity_check": report["integrity_check"],
            "foreign_key_violation_count": report["foreign_key_violation_count"],
            "user_version": report["user_version"],
            "content_sha256": report["content"]["content_sha256"],
            "query_sha256": report["query_probe"]["result_sha256"],
        }
    final_persisted = _read_bounded_json_regular(
        receipt_path,
        maximum_bytes=MAX_RECEIPT_BYTES,
        field="persisted compaction receipt final boundary",
    )
    if final_persisted != persisted or validate_compaction_receipt(final_persisted) != sealed:
        raise CorpusCompactionError(
            "session_verification_failed", "compaction receipt changed semantically"
        )
    if (
        _custody_identity(_safe_regular(receipt_path, RECEIPT_NAME))
        != _custody_identity(initial[RECEIPT_NAME])
    ):
        raise CorpusCompactionError(
            "identity_changed", "compaction receipt identity changed"
        )
    for kind in ("rollback", "candidate"):
        expected = sealed["artifacts"][kind]
        name = str(expected["filename"])
        digest, final = _hash_regular(
            session / name,
            expected=initial[name],
            maximum_bytes=maximum_bytes,
        )
        if (
            digest != expected["sha256"]
            or _custody_identity(final) != _custody_identity(initial[name])
        ):
            raise CorpusCompactionError(
                "session_verification_failed", "%s changed at final boundary" % kind
            )
    if (
        {child.name for child in session.iterdir()} != allowed
        or _custody_identity(_safe_private_directory(session, "compaction session"))
        != _custody_identity(session_initial)
    ):
        raise CorpusCompactionError(
            "session_verification_failed", "session custody changed during verification"
        )
    if (
        reports["rollback"]["content"]["content_sha256"]
        != reports["candidate"]["content"]["content_sha256"]
        or reports["rollback"]["query_probe"]["result_sha256"]
        != reports["candidate"]["query_probe"]["result_sha256"]
    ):
        raise CorpusCompactionError(
            "session_verification_failed", "retained artifact parity failed"
        )
    completed = _wall_clock_utc()
    verification: Dict[str, Any] = {
        "schema_version": SESSION_VERIFICATION_SCHEMA,
        "started_at": _render_utc(started),
        "completed_at": _render_utc(completed),
        "duration_milliseconds": _duration_milliseconds(started, completed),
        "compaction_receipt_sha256": sealed["receipt_sha256"],
        "session_path_disclosed": False,
        "verifier_source_accessed": False,
        "verifier_production_write_attempted": False,
        "activation_state_checked": False,
        "receipt_activation_status": sealed["activation"]["status"],
        "cooperative_source_session_operation_lease_held": True,
        "noncooperative_same_owner_mutation_excluded": False,
        "exact_closed_session_layout": True,
        "artifacts": artifacts,
        "content_parity": True,
        "query_parity": True,
        "verification_sha256": "",
    }
    verification["verification_sha256"] = _sha256_json(
        {key: item for key, item in verification.items() if key != "verification_sha256"}
    )
    return validate_compaction_session_verification(verification)


def verify_compaction_session(session_directory: Union[str, Path]) -> Dict[str, Any]:
    """Repeat the retained rollback/candidate reports under an exclusive lease.

    The verifier accepts only a private retained session. It records directory
    and file identities, re-reads the receipt semantically, and re-hashes both
    artifacts at named observation boundaries under a cooperative lease. It
    receives no production locator and performs no activation-state check.
    """

    session = _absolute_real(session_directory, "compaction session")
    started = _wall_clock_utc()
    with _session_operation_lease(
        session, "verify_compaction_session"
    ) as session_initial:
        return _verify_compaction_session_under_lease(
            session, session_initial, started=started
        )


def _restore_operation_id(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 160:
        raise CorpusCompactionError(
            "operation_id_invalid", "restore operation_id is invalid"
        )
    if any(not (character.isalnum() or character in "._:-") for character in value):
        raise CorpusCompactionError(
            "operation_id_invalid", "restore operation_id uses unsafe characters"
        )
    return value


def _restore_capacity_observation(
    root: Path,
    *,
    operation_id: str,
    phase: str,
    expected_device: int,
    untouched_reserve_bytes: int,
) -> Dict[str, Any]:
    if phase not in RESTORE_CAPACITY_PHASES:
        raise CorpusCompactionError("capacity_phase_invalid", "restore capacity phase is invalid")
    details = _safe_private_directory(root, "restore root")
    if int(details.st_dev) != expected_device:
        raise CorpusCompactionError(
            "volume_mismatch", "restore root and candidate must use one filesystem"
        )
    usage = _disk_usage(root)
    important, important_status = _important_usage_capacity(root)
    if important is not None and important < int(usage.free):
        important = None
        important_status = {
            **important_status,
            "status": "measurement_inconsistent_below_immediate_free",
        }
    if important is not None and important > int(usage.total):
        important = None
        important_status = {
            **important_status,
            "status": "measurement_inconsistent_above_volume_total",
        }
    measured = _wall_clock_utc()
    expires = measured + timedelta(seconds=CAPACITY_RECEIPT_TTL_SECONDS)
    build_peak = CLONE_METADATA_HEADROOM_BYTES + 4096
    required = untouched_reserve_bytes + build_peak
    immediately_free = int(usage.free)
    ok = immediately_free >= required
    receipt: Dict[str, Any] = {
        "schema_version": ISOLATED_RESTORE_CAPACITY_SCHEMA,
        "operation_id": operation_id,
        "phase": phase,
        "filesystem_device": expected_device,
        "volume_total_bytes": int(usage.total),
        "immediately_free_bytes": immediately_free,
        "important_usage_available_bytes": important,
        "important_usage_measurement_status": str(important_status.get("status")),
        "estimated_reclaimable_bytes": (
            max(0, int(important) - immediately_free)
            if important is not None
            else None
        ),
        "build_peak_bytes": build_peak,
        "untouched_reserve_bytes": untouched_reserve_bytes,
        "required_free_bytes": required,
        "capacity_basis": "immediately_free_clone_reserve_gate",
        "measured_at": _render_utc(measured),
        "expires_at": _render_utc(expires),
        "receipt_ttl_seconds": CAPACITY_RECEIPT_TTL_SECONDS,
        "ok": ok,
        "result": "capacity_ready_for_attempt_only" if ok else "capacity_blocked",
        "receipt_sha256": "",
    }
    receipt["receipt_sha256"] = _receipt_digest(receipt)
    return _validate_restore_capacity_receipt(receipt)


def _validate_restore_capacity_receipt(value: Mapping[str, Any]) -> Dict[str, Any]:
    receipt = _require_keys(
        value,
        {
            "schema_version",
            "operation_id",
            "phase",
            "filesystem_device",
            "volume_total_bytes",
            "immediately_free_bytes",
            "important_usage_available_bytes",
            "important_usage_measurement_status",
            "estimated_reclaimable_bytes",
            "build_peak_bytes",
            "untouched_reserve_bytes",
            "required_free_bytes",
            "capacity_basis",
            "measured_at",
            "expires_at",
            "receipt_ttl_seconds",
            "ok",
            "result",
            "receipt_sha256",
        },
        "restore capacity receipt",
    )
    if receipt["schema_version"] != ISOLATED_RESTORE_CAPACITY_SCHEMA:
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity schema is invalid")
    _restore_operation_id(receipt["operation_id"])
    if receipt["phase"] not in RESTORE_CAPACITY_PHASES:
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity phase is invalid")
    if receipt["receipt_sha256"] != _receipt_digest(receipt):
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity digest is invalid")
    measured = _utc_datetime(receipt["measured_at"], "capacity.measured_at")
    expires = _utc_datetime(receipt["expires_at"], "capacity.expires_at")
    if (
        expires <= measured
        or int((expires - measured).total_seconds()) != CAPACITY_RECEIPT_TTL_SECONDS
        or receipt["receipt_ttl_seconds"] != CAPACITY_RECEIPT_TTL_SECONDS
    ):
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity window is invalid")
    for key in (
        "filesystem_device",
        "volume_total_bytes",
        "immediately_free_bytes",
        "build_peak_bytes",
        "untouched_reserve_bytes",
        "required_free_bytes",
    ):
        _receipt_integer(receipt[key], "capacity.%s" % key, positive=key == "volume_total_bytes")
    if receipt["build_peak_bytes"] != CLONE_METADATA_HEADROOM_BYTES + 4096:
        raise CorpusCompactionError("capacity_receipt_invalid", "restore clone peak is invalid")
    if receipt["untouched_reserve_bytes"] < DEFAULT_UNTOUCHED_RESERVE_BYTES:
        raise CorpusCompactionError("capacity_receipt_invalid", "restore reserve is below protocol")
    required = receipt["build_peak_bytes"] + receipt["untouched_reserve_bytes"]
    ok = receipt["immediately_free_bytes"] >= required
    if (
        receipt["volume_total_bytes"] < receipt["immediately_free_bytes"]
        or receipt["required_free_bytes"] != required
        or receipt["capacity_basis"] != "immediately_free_clone_reserve_gate"
        or receipt["ok"] is not ok
        or receipt["result"]
        != ("capacity_ready_for_attempt_only" if ok else "capacity_blocked")
    ):
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity arithmetic is invalid")
    important = receipt["important_usage_available_bytes"]
    reclaimable = receipt["estimated_reclaimable_bytes"]
    if important is None:
        if reclaimable is not None:
            raise CorpusCompactionError("capacity_receipt_invalid", "restore reclaimable bytes are invented")
    else:
        _receipt_integer(important, "capacity.important_usage_available_bytes")
        _receipt_integer(reclaimable, "capacity.estimated_reclaimable_bytes")
        if (
            important < receipt["immediately_free_bytes"]
            or important > receipt["volume_total_bytes"]
            or reclaimable != (important - receipt["immediately_free_bytes"])
        ):
            raise CorpusCompactionError("capacity_receipt_invalid", "restore important-use bytes are invalid")
    status = receipt["important_usage_measurement_status"]
    if (
        not isinstance(status, str)
        or not status
        or len(status.encode("utf-8")) > 160
    ):
        raise CorpusCompactionError("capacity_receipt_invalid", "restore capacity status is invalid")
    return receipt


def _restore_capacity_is_live(
    receipt: Mapping[str, Any], *, at: Optional[datetime] = None
) -> bool:
    try:
        selected = _validate_restore_capacity_receipt(receipt)
    except CorpusCompactionError:
        return False
    measured = _utc_datetime(selected["measured_at"], "capacity.measured_at")
    expires = _utc_datetime(selected["expires_at"], "capacity.expires_at")
    current = at or _wall_clock_utc()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return measured <= current.astimezone(timezone.utc) < expires


def _run_apfs_clone(source: Path, destination: Path) -> Any:
    """Invoke clonefile(2) directly; never enter a copy-capable utility path."""

    try:
        library = ctypes.CDLL(None, use_errno=True)
        clonefile = library.clonefile
    except (AttributeError, OSError) as exc:
        raise CorpusCompactionError(
            "apfs_clone_unavailable", "clonefile(2) is unavailable"
        ) from exc
    clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    clonefile.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = clonefile(os.fsencode(source), os.fsencode(destination), 0)
    if result != 0:
        error_number = ctypes.get_errno()
        raise CorpusCompactionError(
            "apfs_clone_unavailable",
            "clonefile(2) failed without byte-copy fallback (errno %d)"
            % error_number,
        )
    return {
        "method": "clonefile_syscall",
        "succeeded": True,
        "fallback_attempted": False,
    }


def _cleanup_failed_restore_session(
    session: Path, *, expected_directory: Optional[os.stat_result] = None
) -> None:
    try:
        details = session.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise CorpusCompactionError(
            "restore_cleanup_refused", "failed restore session is unsafe"
        )
    if (
        expected_directory is not None
        and _directory_anchor(details) != _directory_anchor(expected_directory)
    ):
        raise CorpusCompactionError(
            "restore_cleanup_refused", "failed restore session identity changed"
        )
    allowed = {RESTORED_CANDIDATE_NAME, RESTORE_RECEIPT_NAME}
    for child in session.iterdir():
        if child.name not in allowed:
            raise CorpusCompactionError(
                "restore_cleanup_refused", "failed restore session contains an unknown entry"
            )
        current = child.lstat()
        if not (stat.S_ISREG(current.st_mode) or stat.S_ISLNK(current.st_mode)):
            raise CorpusCompactionError(
                "restore_cleanup_refused", "failed restore artifact is unsafe"
            )
        child.unlink()
    parent = session.parent
    session.rmdir()
    _fsync_directory(parent)


def _persist_restore_receipt(path: Path, receipt: Mapping[str, Any]) -> None:
    payload = (canonical_json(dict(receipt)) + "\n").encode("utf-8")
    if len(payload) > MAX_RECEIPT_BYTES:
        raise CorpusCompactionError("receipt_too_large", "restore receipt exceeded its bound")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = -1
    try:
        descriptor = os.open(str(path), flags, 0o600)
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise CorpusCompactionError("receipt_write_failed", "restore receipt write stalled")
            offset += written
        os.fsync(descriptor)
    except OSError as exc:
        raise CorpusCompactionError("receipt_write_failed", "restore receipt could not be written") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def validate_compaction_restore_receipt(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Strictly validate one path-redacted isolated clone-restore receipt."""

    receipt = _require_keys(
        value,
        {
            "schema_version",
            "operation_id",
            "started_at",
            "completed_at",
            "duration_milliseconds",
            "compaction_receipt_sha256",
            "session_verification_sha256",
            "session_path_disclosed",
            "retained_candidate",
            "restore",
            "capacity_observations",
            "verification",
            "truth_boundary",
            "cleanup",
            "receipt_sha256",
        },
        "isolated restore receipt",
    )
    if receipt["schema_version"] != ISOLATED_RESTORE_RECEIPT_SCHEMA:
        raise CorpusCompactionError("receipt_invalid", "isolated restore schema is invalid")
    operation_id = _restore_operation_id(receipt["operation_id"])
    started = _utc_datetime(receipt["started_at"], "restore.started_at")
    completed = _utc_datetime(receipt["completed_at"], "restore.completed_at")
    _receipt_integer(
        receipt["duration_milliseconds"], "restore.duration_milliseconds"
    )
    if (
        receipt["duration_milliseconds"]
        != _duration_milliseconds(started, completed)
        or not _is_digest(receipt["compaction_receipt_sha256"])
        or not _is_digest(receipt["session_verification_sha256"])
        or receipt["session_path_disclosed"] is not False
        or receipt["receipt_sha256"] != _receipt_digest(receipt)
    ):
        raise CorpusCompactionError("receipt_invalid", "isolated restore binding is invalid")
    source = _require_keys(
        receipt["retained_candidate"],
        {
            "path_disclosed",
            "filesystem_device",
            "logical_bytes",
            "sha256",
            "mode",
            "single_link_regular_file",
            "boundary_identity_and_digest_match",
        },
        "isolated restore retained candidate",
    )
    restored = _require_keys(
        receipt["restore"],
        {
            "path_disclosed",
            "filename",
            "copy_method",
            "fallback_attempted",
            "filesystem_device",
            "logical_bytes",
            "sha256",
            "mode",
            "single_link_regular_file",
            "inode_distinct_from_source",
            "fsynced",
        },
        "isolated restore artifact",
    )
    for row, field in ((source, "source"), (restored, "restore")):
        _receipt_integer(row["filesystem_device"], "%s.filesystem_device" % field)
        _receipt_integer(row["logical_bytes"], "%s.logical_bytes" % field, positive=True)
        if not _is_digest(row["sha256"]):
            raise CorpusCompactionError("receipt_invalid", "%s digest is invalid" % field)
    if (
        source["path_disclosed"] is not False
        or source["mode"] != "0600"
        or source["single_link_regular_file"] is not True
        or source["boundary_identity_and_digest_match"] is not True
    ):
        raise CorpusCompactionError("receipt_invalid", "isolated restore source truth is invalid")
    if (
        restored["path_disclosed"] is not False
        or restored["filename"] != RESTORED_CANDIDATE_NAME
        or restored["copy_method"] != "clonefile_syscall"
        or restored["fallback_attempted"] is not False
        or restored["mode"] != "0600"
        or restored["single_link_regular_file"] is not True
        or restored["inode_distinct_from_source"] is not True
        or restored["fsynced"] is not True
        or restored["filesystem_device"] != source["filesystem_device"]
        or restored["logical_bytes"] != source["logical_bytes"]
        or restored["sha256"] != source["sha256"]
    ):
        raise CorpusCompactionError("receipt_invalid", "isolated clone truth is invalid")
    observations = receipt["capacity_observations"]
    if not isinstance(observations, list) or len(observations) != len(RESTORE_CAPACITY_PHASES):
        raise CorpusCompactionError("receipt_invalid", "isolated restore capacity is incomplete")
    for expected_phase, observation in zip(RESTORE_CAPACITY_PHASES, observations):
        capacity = _validate_restore_capacity_receipt(observation)
        if (
            capacity["phase"] != expected_phase
            or capacity["operation_id"] != operation_id
            or capacity["filesystem_device"] != source["filesystem_device"]
            or capacity["ok"] is not True
        ):
            raise CorpusCompactionError("receipt_invalid", "isolated restore capacity binding is invalid")
    measured_times = [
        _utc_datetime(item["measured_at"], "capacity.measured_at")
        for item in observations
    ]
    if (
        measured_times != sorted(measured_times)
        or measured_times[0] < started
        or measured_times[-1] > completed
        or len({item["untouched_reserve_bytes"] for item in observations}) != 1
    ):
        raise CorpusCompactionError(
            "receipt_invalid", "isolated restore capacity chronology is invalid"
        )
    verification = _require_keys(
        receipt["verification"],
        {
            "database_report_sha256",
            "matched_sealed_candidate_report",
            "integrity_check",
            "foreign_key_violation_count",
            "user_version",
            "content_sha256",
            "query_sha256",
        },
        "isolated restore verification",
    )
    if (
        not _is_digest(verification["database_report_sha256"])
        or verification["matched_sealed_candidate_report"] is not True
        or verification["integrity_check"] != "ok"
        or verification["foreign_key_violation_count"] != 0
        or verification["user_version"] != CORPUS_SCHEMA_VERSION
        or not _is_digest(verification["content_sha256"])
        or not _is_digest(verification["query_sha256"])
    ):
        raise CorpusCompactionError("receipt_invalid", "isolated restore verification is invalid")
    truth = _require_keys(
        receipt["truth_boundary"],
        {
            "same_device_copy_on_write",
            "clonefile_syscall_succeeded",
            "independent_storage",
            "device_loss_protection",
            "verifier_source_accessed",
            "verifier_production_write_attempted",
            "activation_state_checked",
            "receipt_activation_status",
            "cooperative_source_session_operation_lease_held",
            "noncooperative_same_owner_mutation_excluded",
            "full_data_backup_proven",
        },
        "isolated restore truth boundary",
    )
    if truth != {
        "same_device_copy_on_write": True,
        "clonefile_syscall_succeeded": True,
        "independent_storage": False,
        "device_loss_protection": False,
        "verifier_source_accessed": False,
        "verifier_production_write_attempted": False,
        "activation_state_checked": False,
        "receipt_activation_status": "operator_required_not_executed",
        "cooperative_source_session_operation_lease_held": True,
        "noncooperative_same_owner_mutation_excluded": False,
        "full_data_backup_proven": False,
    }:
        raise CorpusCompactionError("receipt_invalid", "isolated restore truth boundary is invalid")
    cleanup = _require_keys(
        receipt["cleanup"],
        {
            "api",
            "success_retained_until_explicit_cleanup",
            "automatic_on_failure",
            "exact_names",
        },
        "isolated restore cleanup",
    )
    if (
        cleanup["api"] != "cleanup_compaction_restore_session"
        or cleanup["success_retained_until_explicit_cleanup"] is not True
        or cleanup["automatic_on_failure"] is not True
        or cleanup["exact_names"] != [RESTORED_CANDIDATE_NAME, RESTORE_RECEIPT_NAME]
    ):
        raise CorpusCompactionError("receipt_invalid", "isolated restore cleanup truth is invalid")
    return receipt


def verify_compaction_clone_restore(
    session_directory: Union[str, Path],
    restore_root: Union[str, Path],
    *,
    operation_id: str,
    untouched_reserve_bytes: int = DEFAULT_UNTOUCHED_RESERVE_BYTES,
) -> Dict[str, Any]:
    """Clone and fully verify one candidate in an isolated same-device session.

    This API is deliberately APFS-clone-only.  It never falls back to a byte
    copy, never accepts a production locator, and never replaces any path.
    """

    selected_operation = _restore_operation_id(operation_id)
    if (
        isinstance(untouched_reserve_bytes, bool)
        or not isinstance(untouched_reserve_bytes, int)
        or untouched_reserve_bytes < DEFAULT_UNTOUCHED_RESERVE_BYTES
    ):
        raise CorpusCompactionError(
            "reserve_invalid", "restore reserve cannot be below 64 GiB"
        )
    source_session = _absolute_real(session_directory, "compaction session")
    target_root = _absolute_real(restore_root, "restore root")
    started = _wall_clock_utc()
    restore_session: Optional[Path] = None
    restore_session_initial: Optional[os.stat_result] = None
    with _session_operation_lease(
        source_session, "verify_compaction_clone_restore"
    ) as source_session_initial:
        target_root_initial = _safe_private_directory(target_root, "restore root")
        if _inside(target_root, source_session) or _inside(source_session, target_root):
            raise CorpusCompactionError(
                "unsafe_path", "restore root cannot overlap compaction custody"
            )
        if int(source_session_initial.st_dev) != int(target_root_initial.st_dev):
            raise CorpusCompactionError(
                "volume_mismatch", "APFS clone restore must be same-device"
            )
        session_verification = _verify_compaction_session_under_lease(
            source_session, source_session_initial, started=started
        )
        initial_files: Dict[str, os.stat_result] = {
            RECEIPT_NAME: _safe_regular(source_session / RECEIPT_NAME, RECEIPT_NAME),
            ROLLBACK_NAME: _safe_regular(source_session / ROLLBACK_NAME, ROLLBACK_NAME),
            CANDIDATE_NAME: _safe_regular(source_session / CANDIDATE_NAME, CANDIDATE_NAME),
        }
        persisted_stage = _read_bounded_json_regular(
            source_session / RECEIPT_NAME,
            maximum_bytes=MAX_RECEIPT_BYTES,
            field="persisted compaction receipt",
        )
        sealed_stage = validate_compaction_receipt(persisted_stage)
        if (
            session_verification["compaction_receipt_sha256"]
            != sealed_stage["receipt_sha256"]
            or _custody_identity(
                _safe_regular(source_session / RECEIPT_NAME, RECEIPT_NAME)
            )
            != _custody_identity(initial_files[RECEIPT_NAME])
        ):
            raise CorpusCompactionError(
                "session_verification_failed", "session verification binding failed"
            )
        candidate_expected = sealed_stage["artifacts"]["candidate"]
        candidate = source_session / str(candidate_expected["filename"])
        candidate_before = initial_files[CANDIDATE_NAME]
        if (
            stat.S_IMODE(candidate_before.st_mode) != 0o600
            or int(candidate_before.st_dev) != int(target_root_initial.st_dev)
            or int(candidate_before.st_size) != int(candidate_expected["logical_bytes"])
        ):
            raise CorpusCompactionError(
                "restore_source_invalid", "candidate clone source is invalid"
            )
        before_clone = _restore_capacity_observation(
            target_root,
            operation_id=selected_operation,
            phase="before_clone",
            expected_device=int(candidate_before.st_dev),
            untouched_reserve_bytes=untouched_reserve_bytes,
        )
        if before_clone["ok"] is not True or not _restore_capacity_is_live(
            before_clone, at=_wall_clock_utc()
        ):
            raise CorpusCompactionError(
                "capacity_blocked", "fresh restore capacity receipt did not pass"
            )
        prefix = ".hapa-corpus-restore-%s-" % hashlib.sha256(
            selected_operation.encode("utf-8")
        ).hexdigest()[:16]
        try:
            restore_session = Path(
                tempfile.mkdtemp(prefix=prefix, dir=str(target_root))
            )
            os.chmod(str(restore_session), 0o700)
            restore_session_initial = _safe_private_directory(
                restore_session, "isolated restore session"
            )
            _fsync_directory(target_root)
            restored = restore_session / RESTORED_CANDIDATE_NAME
            transport = _run_apfs_clone(candidate, restored)
            if transport != {
                "method": "clonefile_syscall",
                "succeeded": True,
                "fallback_attempted": False,
            }:
                raise CorpusCompactionError(
                    "apfs_clone_unavailable",
                    "clone transport did not prove clonefile-only success",
                )
            raw = restored.lstat()
            if (
                stat.S_ISLNK(raw.st_mode)
                or not stat.S_ISREG(raw.st_mode)
                or int(raw.st_nlink) != 1
                or int(raw.st_dev) != int(candidate_before.st_dev)
                or int(raw.st_ino) == int(candidate_before.st_ino)
                or int(raw.st_size) != int(candidate_expected["logical_bytes"])
            ):
                raise CorpusCompactionError(
                    "apfs_clone_invalid",
                    "clonefile did not create separate single-link custody",
                )
            descriptor = -1
            try:
                descriptor = os.open(
                    str(restored), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                )
                opened = os.fstat(descriptor)
                if _custody_identity(opened) != _custody_identity(raw):
                    raise CorpusCompactionError(
                        "identity_changed", "restored clone identity changed"
                    )
                os.fchmod(descriptor, 0o600)
                os.fsync(descriptor)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
            restored_initial = _safe_regular(restored, RESTORED_CANDIDATE_NAME)
            if stat.S_IMODE(restored_initial.st_mode) != 0o600:
                raise CorpusCompactionError(
                    "apfs_clone_invalid", "restored clone mode is invalid"
                )
            restored_digest, restored_hash_boundary = _hash_regular(
                restored,
                expected=restored_initial,
                maximum_bytes=int(candidate_expected["logical_bytes"]),
            )
            if restored_digest != candidate_expected["sha256"]:
                raise CorpusCompactionError(
                    "apfs_clone_invalid", "restored clone digest is invalid"
                )
            _fsync_directory(restore_session)
            after_clone = _restore_capacity_observation(
                target_root,
                operation_id=selected_operation,
                phase="after_clone",
                expected_device=int(candidate_before.st_dev),
                untouched_reserve_bytes=untouched_reserve_bytes,
            )
            if after_clone["ok"] is not True or not _restore_capacity_is_live(
                after_clone, at=_wall_clock_utc()
            ):
                raise CorpusCompactionError(
                    "capacity_drift_blocked", "clone breached the reserve"
                )
            report = _database_report(
                restored,
                allow_supported_prior=False,
                maximum_rows=int(sealed_stage["workflow"]["bounded_content_rows"]),
            )
            if report != sealed_stage["verification"]["candidate"]:
                raise CorpusCompactionError(
                    "restore_parity_failed",
                    "isolated clone report differs from the sealed candidate",
                )

            final_stage = _read_bounded_json_regular(
                source_session / RECEIPT_NAME,
                maximum_bytes=MAX_RECEIPT_BYTES,
                field="persisted compaction receipt final restore boundary",
            )
            if (
                final_stage != persisted_stage
                or validate_compaction_receipt(final_stage) != sealed_stage
                or _custody_identity(
                    _safe_regular(source_session / RECEIPT_NAME, RECEIPT_NAME)
                )
                != _custody_identity(initial_files[RECEIPT_NAME])
            ):
                raise CorpusCompactionError(
                    "identity_changed", "retained receipt changed during restore proof"
                )
            maximum_source_bytes = int(
                sealed_stage["workflow"]["bounded_source_bytes"]
            )
            for kind in ("rollback", "candidate"):
                expected = sealed_stage["artifacts"][kind]
                name = str(expected["filename"])
                digest, final = _hash_regular(
                    source_session / name,
                    expected=initial_files[name],
                    maximum_bytes=maximum_source_bytes,
                )
                if (
                    digest != expected["sha256"]
                    or _custody_identity(final)
                    != _custody_identity(initial_files[name])
                ):
                    raise CorpusCompactionError(
                        "identity_changed", "%s changed at restore boundary" % kind
                    )
            restored_digest, restored_final = _hash_regular(
                restored,
                expected=restored_hash_boundary,
                maximum_bytes=int(candidate_expected["logical_bytes"]),
            )
            if (
                restored_digest != candidate_expected["sha256"]
                or {child.name for child in source_session.iterdir()}
                != {ROLLBACK_NAME, CANDIDATE_NAME, RECEIPT_NAME}
                or _custody_identity(
                    _safe_private_directory(source_session, "compaction session")
                )
                != _custody_identity(source_session_initial)
            ):
                raise CorpusCompactionError(
                    "identity_changed", "restore boundary custody changed"
                )
            after_verification = _restore_capacity_observation(
                target_root,
                operation_id=selected_operation,
                phase="after_verification",
                expected_device=int(candidate_before.st_dev),
                untouched_reserve_bytes=untouched_reserve_bytes,
            )
            if after_verification["ok"] is not True or not _restore_capacity_is_live(
                after_verification, at=_wall_clock_utc()
            ):
                raise CorpusCompactionError(
                    "capacity_drift_blocked",
                    "verification no longer preserves the reserve",
                )
            completed = _wall_clock_utc()
            receipt: Dict[str, Any] = {
                "schema_version": ISOLATED_RESTORE_RECEIPT_SCHEMA,
                "operation_id": selected_operation,
                "started_at": _render_utc(started),
                "completed_at": _render_utc(completed),
                "duration_milliseconds": _duration_milliseconds(started, completed),
                "compaction_receipt_sha256": sealed_stage["receipt_sha256"],
                "session_verification_sha256": session_verification[
                    "verification_sha256"
                ],
                "session_path_disclosed": False,
                "retained_candidate": {
                    "path_disclosed": False,
                    "filesystem_device": int(initial_files[CANDIDATE_NAME].st_dev),
                    "logical_bytes": int(initial_files[CANDIDATE_NAME].st_size),
                    "sha256": str(candidate_expected["sha256"]),
                    "mode": "0600",
                    "single_link_regular_file": True,
                    "boundary_identity_and_digest_match": True,
                },
                "restore": {
                    "path_disclosed": False,
                    "filename": RESTORED_CANDIDATE_NAME,
                    "copy_method": "clonefile_syscall",
                    "fallback_attempted": False,
                    "filesystem_device": int(restored_final.st_dev),
                    "logical_bytes": int(restored_final.st_size),
                    "sha256": restored_digest,
                    "mode": "0600",
                    "single_link_regular_file": True,
                    "inode_distinct_from_source": int(restored_final.st_ino)
                    != int(initial_files[CANDIDATE_NAME].st_ino),
                    "fsynced": True,
                },
                "capacity_observations": [
                    before_clone,
                    after_clone,
                    after_verification,
                ],
                "verification": {
                    "database_report_sha256": _sha256_json(report),
                    "matched_sealed_candidate_report": True,
                    "integrity_check": report["integrity_check"],
                    "foreign_key_violation_count": report[
                        "foreign_key_violation_count"
                    ],
                    "user_version": report["user_version"],
                    "content_sha256": report["content"]["content_sha256"],
                    "query_sha256": report["query_probe"]["result_sha256"],
                },
                "truth_boundary": {
                    "same_device_copy_on_write": True,
                    "clonefile_syscall_succeeded": True,
                    "independent_storage": False,
                    "device_loss_protection": False,
                    "verifier_source_accessed": False,
                    "verifier_production_write_attempted": False,
                    "activation_state_checked": False,
                    "receipt_activation_status": sealed_stage["activation"]["status"],
                    "cooperative_source_session_operation_lease_held": True,
                    "noncooperative_same_owner_mutation_excluded": False,
                    "full_data_backup_proven": False,
                },
                "cleanup": {
                    "api": "cleanup_compaction_restore_session",
                    "success_retained_until_explicit_cleanup": True,
                    "automatic_on_failure": True,
                    "exact_names": [
                        RESTORED_CANDIDATE_NAME,
                        RESTORE_RECEIPT_NAME,
                    ],
                },
                "receipt_sha256": "",
            }
            receipt["receipt_sha256"] = _receipt_digest(receipt)
            sealed_restore = validate_compaction_restore_receipt(receipt)
            restore_receipt_path = restore_session / RESTORE_RECEIPT_NAME
            _persist_restore_receipt(restore_receipt_path, sealed_restore)
            _fsync_directory(restore_session)
            persisted_restore = _read_bounded_json_regular(
                restore_receipt_path,
                maximum_bytes=MAX_RECEIPT_BYTES,
                field="persisted isolated restore receipt",
            )
            final_restored_digest, final_restored = _hash_regular(
                restored,
                expected=restored_final,
                maximum_bytes=int(candidate_expected["logical_bytes"]),
            )
            if (
                persisted_restore != sealed_restore
                or validate_compaction_restore_receipt(persisted_restore)
                != sealed_restore
                or final_restored_digest != candidate_expected["sha256"]
                or _custody_identity(final_restored)
                != _custody_identity(restored_final)
                or {child.name for child in restore_session.iterdir()}
                != {RESTORED_CANDIDATE_NAME, RESTORE_RECEIPT_NAME}
                or _directory_anchor(
                    _safe_private_directory(
                        restore_session, "isolated restore session"
                    )
                )
                != _directory_anchor(restore_session_initial)
                or _directory_anchor(
                    _safe_private_directory(target_root, "restore root")
                )
                != _directory_anchor(target_root_initial)
            ):
                raise CorpusCompactionError(
                    "restore_layout_invalid", "sealed restore custody changed"
                )
            return {
                "receipt": sealed_restore,
                "restore_session_directory": str(restore_session),
                "artifact_path": str(restored),
            }
        except Exception:
            if restore_session is not None:
                _cleanup_failed_restore_session(
                    restore_session, expected_directory=restore_session_initial
                )
            raise


def _cleanup_compaction_restore_session_under_lease(
    session: Path, sealed: Mapping[str, Any]
) -> Dict[str, Any]:
    """Remove one validated isolated restore while its lease is held."""

    _safe_private_directory(session, "isolated restore session")
    allowed = {RESTORED_CANDIDATE_NAME, RESTORE_RECEIPT_NAME}
    if {child.name for child in session.iterdir()} != allowed:
        raise CorpusCompactionError(
            "restore_cleanup_refused", "isolated restore session entries are inexact"
        )
    persisted = _read_bounded_json_regular(
        session / RESTORE_RECEIPT_NAME,
        maximum_bytes=MAX_RECEIPT_BYTES,
        field="persisted isolated restore receipt",
    )
    if persisted != sealed:
        raise CorpusCompactionError(
            "restore_cleanup_refused", "persisted isolated restore receipt differs"
        )
    expected = sealed["restore"]
    restored = session / RESTORED_CANDIDATE_NAME
    before = _safe_regular(restored, RESTORED_CANDIDATE_NAME)
    digest, after = _hash_regular(
        restored,
        expected=before,
        maximum_bytes=int(expected["logical_bytes"]),
    )
    if (
        digest != expected["sha256"]
        or int(after.st_size) != int(expected["logical_bytes"])
        or int(after.st_dev) != int(expected["filesystem_device"])
        or stat.S_IMODE(after.st_mode) != 0o600
    ):
        raise CorpusCompactionError(
            "restore_cleanup_refused", "isolated restore artifact custody changed"
        )
    restored.unlink()
    (session / RESTORE_RECEIPT_NAME).unlink()
    parent = session.parent
    session.rmdir()
    _fsync_directory(parent)
    return {
        "ok": True,
        "removed": [RESTORED_CANDIDATE_NAME, RESTORE_RECEIPT_NAME],
        "verifier_source_accessed": False,
        "verifier_production_write_attempted": False,
        "activation_state_checked": False,
        "cooperative_restore_session_operation_lease_held": True,
    }


def cleanup_compaction_restore_session(
    session_directory: Union[str, Path], receipt: Mapping[str, Any]
) -> Dict[str, Any]:
    """Remove only one exact verified isolated-restore session."""

    sealed = validate_compaction_restore_receipt(receipt)
    session = _absolute_real(session_directory, "isolated restore session")
    with _session_operation_lease(
        session, "cleanup_compaction_restore_session"
    ):
        return _cleanup_compaction_restore_session_under_lease(session, sealed)


def _cleanup_compaction_session_under_lease(
    session: Path, sealed: Mapping[str, Any]
) -> Dict[str, Any]:
    """Remove verified retained artifacts while their lease is held."""

    _safe_private_directory(session, "compaction session")
    allowed = {ROLLBACK_NAME, CANDIDATE_NAME, RECEIPT_NAME}
    actual = {child.name for child in session.iterdir()}
    if not actual.issubset(allowed) or RECEIPT_NAME not in actual:
        raise CorpusCompactionError(
            "cleanup_refused", "session contains missing or unknown custody entries"
        )
    receipt_path = session / RECEIPT_NAME
    details = _safe_regular(receipt_path, RECEIPT_NAME)
    if details.st_size > MAX_RECEIPT_BYTES:
        raise CorpusCompactionError("cleanup_refused", "persisted receipt exceeds its bound")
    persisted = _read_bounded_json_regular(
        receipt_path,
        maximum_bytes=MAX_RECEIPT_BYTES,
        field="persisted compaction receipt",
    )
    if persisted != sealed:
        raise CorpusCompactionError("cleanup_refused", "persisted receipt does not match")
    for kind in ("candidate", "rollback"):
        path = session / sealed["artifacts"][kind]["filename"]
        if not path.exists() and not path.is_symlink():
            continue
        expected = sealed["artifacts"][kind]
        digest, current = _hash_regular(
            path, maximum_bytes=max(int(expected["logical_bytes"]), 1)
        )
        if (
            digest != expected["sha256"]
            or current.st_size != expected["logical_bytes"]
            or stat.S_IMODE(current.st_mode) != 0o600
        ):
            raise CorpusCompactionError("cleanup_refused", "artifact custody changed")
    removed: List[str] = []
    for name in (CANDIDATE_NAME, ROLLBACK_NAME, RECEIPT_NAME):
        path = session / name
        try:
            path.unlink()
            removed.append(name)
        except FileNotFoundError:
            pass
    session.rmdir()
    _fsync_directory(session.parent)
    return {
        "ok": True,
        "removed": removed,
        "verifier_source_accessed": False,
        "verifier_production_write_attempted": False,
        "activation_state_checked": False,
        "cooperative_source_session_operation_lease_held": True,
    }


def cleanup_compaction_session(
    session_directory: Union[str, Path], receipt: Mapping[str, Any]
) -> Dict[str, Any]:
    """Remove only verified retained artifacts; never accept a corpus path."""

    sealed = validate_compaction_receipt(receipt)
    session = _absolute_real(session_directory, "compaction session")
    with _session_operation_lease(session, "cleanup_compaction_session"):
        return _cleanup_compaction_session_under_lease(session, sealed)
