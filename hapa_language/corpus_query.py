"""Deterministic bounded queries over sealed WikiDict snapshots.

The legacy corpus remains lossless source custody.  This module builds a
rebuildable, content-addressed query index bound to one verified slice seal and
offers the same bounded envelope shape for legacy and staged-current
snapshots.  It never promotes title alignments to lexical equivalence.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .corpus import CorpusStore, ReadOnlyCorpusStore
from .events import canonical_json, utc_now
from .wikidict_slices import (
    COVERAGE_TRUTH,
    SLICE_CONTENT_SCHEMA,
    SLICE_RECEIPT_SCHEMA,
    TRUTH_BOUNDARY,
)
from .wikidict_current_refresh import capacity_receipt_is_live


QUERY_INDEX_SCHEMA_V1 = "hapa.language.wikidict-query-index.v1"
QUERY_INDEX_SCHEMA_V2 = "hapa.language.wikidict-query-index.v2"
QUERY_INDEX_SCHEMA = QUERY_INDEX_SCHEMA_V1
QUERY_RECEIPT_SCHEMA_V1 = "hapa.language.wikidict-query-receipt.v1"
QUERY_RECEIPT_SCHEMA_V2 = "hapa.language.wikidict-query-receipt.v2"
QUERY_RECEIPT_SCHEMA_V3 = "hapa.language.wikidict-query-receipt.v3"
QUERY_RECEIPT_SCHEMA_V4 = "hapa.language.wikidict-query-receipt.v4"
QUERY_RECEIPT_SCHEMA = QUERY_RECEIPT_SCHEMA_V1
QUERY_RESULT_SCHEMA = "hapa.language.wikidict-query-result.v1"
CURRENT_DEBT_SCHEMA = "hapa.language.wikidict-current-debt.v1"
QUERY_APPLICATION_ID = 0x484C5149  # HLQI
QUERY_USER_VERSION_V1 = 1
QUERY_USER_VERSION_V2 = 2
QUERY_USER_VERSION = QUERY_USER_VERSION_V1
QUERY_STORAGE_PROFILE_V1 = "legacy-v1"
QUERY_STORAGE_PROFILE_V2 = "compact-v2"
QUERY_BUILD_STRATEGY_LEGACY_VACUUM = "legacy-vacuum-v1"
QUERY_BUILD_STRATEGY_LOW_PEAK = "bulk-load-indexes-v1"
QUERY_BUILD_STRATEGY = QUERY_BUILD_STRATEGY_LEGACY_VACUUM
QUERY_SCHEMA_FINGERPRINT_V2 = (
    "bfb6a7998f7b74907487a2497791e9810d06d4be4111d1d0cd188956bbc5c56b"
)
MAX_QUERY_LIMIT = 100
MAX_CYCLE_LANGUAGES = 8
CHUNK_BYTES = 1024 * 1024
SQLITE_PROGRESS_OPCODES = 100_000
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
_V1_RECEIPT_FIELDS = {
    "schema",
    "snapshot_id",
    "snapshot_kind",
    "stable_content_sha256",
    "custody_receipt_sha256",
    "slice_receipt_sha256",
    "corpus_digest",
    "index_content_sha256",
    "row_count",
    "database_bytes",
    "database_sha256",
    "sqlite_application_id",
    "sqlite_user_version",
    "schema_fingerprint",
    "languages",
    "coverage_sha256",
    "fixtures_sha256",
    "topology_summary",
    "truth_boundary",
    "coverage_truth",
    "accepted_for_teaching",
    "discovery_eligible_rows",
    "built_at",
    "receipt_sha256",
}
_V2_RECEIPT_FIELDS = {
    "schema",
    "snapshot_id",
    "snapshot_kind",
    "stable_content_sha256",
    "custody_receipt_sha256",
    "slice_receipt_sha256",
    "index_content_sha256",
    "row_count",
    "database_bytes",
    "database_sha256",
    "sqlite_application_id",
    "sqlite_user_version",
    "schema_fingerprint",
    "languages",
    "coverage_sha256",
    "fixtures_sha256",
    "topology_summary",
    "truth_boundary",
    "coverage_truth",
    "accepted_for_teaching",
    "discovery_eligible_rows",
    "storage_profile",
    "storage_profile_sha256",
    "invariant_policy",
    "sqlite_runtime",
    "receipt_sha256",
}
_V3_RECEIPT_FIELDS = (
    _V1_RECEIPT_FIELDS
    - {"corpus_digest", "built_at"}
    | {
        "storage_profile",
        "sqlite_runtime",
        "build_strategy",
        "build_strategy_sha256",
    }
)
_V4_RECEIPT_FIELDS = _V2_RECEIPT_FIELDS | {
    "build_strategy",
    "build_strategy_sha256",
}
_LOW_PEAK_INDEX_ORDER = (
    "entries_exact_idx",
    "entries_exact_all_idx",
    "entries_prefix_idx",
    "entries_prefix_all_idx",
    "entries_target_idx",
    "entries_direction_idx",
)
_QUERY_STAGE_FILE_NAMES = frozenset(
    {
        "index.sqlite3",
        "index.sqlite3-journal",
        "index.sqlite3-shm",
        "index.sqlite3-wal",
        "receipt.json",
    }
)


def _compact_invariant_policy() -> Dict[str, Any]:
    return {
        "schema": "hapa.language.wikidict-query-invariant-policy.v1",
        "discovery_eligible": False,
        "evidence_source": "wikidict_legacy_exact_source_row",
        "namespace_status": "unknown_namespace",
        "semantic_status_by_row_kind": {
            "pair": "interwiki_title_alignment_only",
            "wordlist": "monolingual_title_membership_only",
        },
        "uncertainty": [
            "numeric_namespace_unknown_and_title_alignment_not_lexical_equivalence"
        ],
    }


def _sqlite_runtime(connection: sqlite3.Connection) -> Dict[str, Any]:
    return {
        "schema": "hapa.language.sqlite-runtime.v1",
        "library_version": str(connection.execute("SELECT sqlite_version()").fetchone()[0]),
        "source_id": str(connection.execute("SELECT sqlite_source_id()").fetchone()[0]),
        "compile_options": sorted(
            str(row[0]) for row in connection.execute("PRAGMA compile_options")
        ),
    }


def _current_sqlite_runtime() -> Dict[str, Any]:
    connection = sqlite3.connect(":memory:")
    try:
        return _sqlite_runtime(connection)
    finally:
        connection.close()


def _storage_profile_sha256(
    sqlite_runtime: Optional[Mapping[str, Any]] = None,
) -> str:
    runtime = dict(sqlite_runtime or _current_sqlite_runtime())
    return _digest_json(
        {
            "schema": QUERY_INDEX_SCHEMA_V2,
            "canonical_schema_fingerprint": _expected_schema_fingerprint(
                QUERY_STORAGE_PROFILE_V2
            ),
            "sqlite_application_id": QUERY_APPLICATION_ID,
            "sqlite_user_version": QUERY_USER_VERSION_V2,
            "storage_profile": QUERY_STORAGE_PROFILE_V2,
            "invariant_policy": _compact_invariant_policy(),
            "sqlite_runtime": runtime,
        }
    )


class CorpusQueryError(RuntimeError):
    """A query index, cursor, snapshot, or bounded request failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _low_peak_build_strategy_policy(
    storage_profile: str,
    sqlite_runtime: Mapping[str, Any],
) -> Dict[str, Any]:
    if storage_profile not in {
        QUERY_STORAGE_PROFILE_V1,
        QUERY_STORAGE_PROFILE_V2,
    }:
        raise CorpusQueryError(
            "storage_profile_invalid", "query storage profile is invalid"
        )
    return {
        "schema": "hapa.language.wikidict-query-build-strategy.v1",
        "strategy": QUERY_BUILD_STRATEGY_LOW_PEAK,
        "storage_profile": storage_profile,
        "sqlite_application_id": QUERY_APPLICATION_ID,
        "sqlite_user_version": (
            QUERY_USER_VERSION_V1
            if storage_profile == QUERY_STORAGE_PROFILE_V1
            else QUERY_USER_VERSION_V2
        ),
        "canonical_schema_fingerprint": _expected_schema_fingerprint(
            storage_profile
        ),
        "sqlite_runtime": json.loads(canonical_json(sqlite_runtime)),
        "table_creation_order": ["entries", "metadata"],
        "row_load_order": "source_row_id_ascending",
        "metadata_load_order": "key_ascending",
        "index_creation_order": list(_LOW_PEAK_INDEX_ORDER),
        "index_build_concurrency": 1,
        "temporary_store": "file",
        "vacuum_after_build": False,
    }


def _low_peak_build_strategy_sha256(
    storage_profile: str,
    sqlite_runtime: Mapping[str, Any],
) -> str:
    return _digest_json(
        _low_peak_build_strategy_policy(storage_profile, sqlite_runtime)
    )


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _digest_json({key: item for key, item in value.items() if key != "receipt_sha256"})


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CorpusQueryError("invalid_request", "%s must be non-empty text" % field)
    return value


def _language(value: Any, field: str = "language") -> str:
    value = _text(value, field)
    if _LANGUAGE_RE.fullmatch(value) is None:
        raise CorpusQueryError("language_invalid", "%s is not a language tag" % field)
    return value


def _limit(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QUERY_LIMIT:
        raise CorpusQueryError(
            "query_limit_invalid", "query limit must be between 1 and %d" % MAX_QUERY_LIMIT
        )
    return value


def _bytes(value: Union[str, bytes], field: str) -> bytes:
    if isinstance(value, bytes):
        result = value
    elif isinstance(value, str):
        result = value.encode("utf-8")
    else:
        raise CorpusQueryError("invalid_request", "%s must be text or bytes" % field)
    if not result or len(result) > 4096:
        raise CorpusQueryError("invalid_request", "%s is outside its byte bound" % field)
    return result


def _file_hash(path: Path) -> Tuple[int, str]:
    if path.is_symlink():
        raise CorpusQueryError("unsafe_file", "query member cannot be a symbolic link")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise CorpusQueryError("unsafe_file", "query member is unavailable") from exc
    digest = hashlib.sha256()
    length = 0
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise CorpusQueryError("unsafe_file", "query members must be single-link regular files")
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
    finally:
        os.close(descriptor)
    return length, digest.hexdigest()


def _acquire_query_staging_lock(staging_parent: Path) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        descriptor = os.open(str(staging_parent), flags)
    except OSError as exc:
        raise CorpusQueryError(
            "query_staging_unsafe", "query staging root is unavailable"
        ) from exc
    try:
        opened = os.fstat(descriptor)
        visible = os.lstat(str(staging_parent))
        if (
            not stat.S_ISDIR(opened.st_mode)
            or not stat.S_ISDIR(visible.st_mode)
            or stat.S_ISLNK(visible.st_mode)
            or (opened.st_dev, opened.st_ino)
            != (visible.st_dev, visible.st_ino)
            or (hasattr(os, "geteuid") and opened.st_uid != os.geteuid())
        ):
            raise CorpusQueryError(
                "query_staging_unsafe",
                "query staging root is not an owner-held real directory",
            )
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        after = os.lstat(str(staging_parent))
        if (
            not stat.S_ISDIR(after.st_mode)
            or stat.S_ISLNK(after.st_mode)
            or (opened.st_dev, opened.st_ino) != (after.st_dev, after.st_ino)
        ):
            raise CorpusQueryError(
                "query_staging_unsafe",
                "query staging root changed while its lock was acquired",
            )
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _release_query_staging_lock(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _validate_stale_query_stage(stage: Path) -> None:
    root_details = os.lstat(str(stage))
    if (
        stat.S_ISLNK(root_details.st_mode)
        or not stat.S_ISDIR(root_details.st_mode)
        or (hasattr(os, "geteuid") and root_details.st_uid != os.geteuid())
    ):
        raise CorpusQueryError(
            "query_staging_unsafe",
            "stale query stage is not an owner-held real directory",
        )
    try:
        members = sorted(os.scandir(str(stage)), key=lambda item: item.name)
    except OSError as exc:
        raise CorpusQueryError(
            "query_staging_unsafe", "stale query stage cannot be enumerated"
        ) from exc
    for member in members:
        if member.name not in _QUERY_STAGE_FILE_NAMES:
            raise CorpusQueryError(
                "query_staging_unsafe",
                "stale query stage contains an unknown member",
            )
        details = os.lstat(member.path)
        if (
            stat.S_ISLNK(details.st_mode)
            or not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (
                hasattr(os, "geteuid") and details.st_uid != os.geteuid()
            )
        ):
            raise CorpusQueryError(
                "query_staging_unsafe",
                "stale query stage contains an unsafe file",
            )
    after = os.lstat(str(stage))
    if (root_details.st_dev, root_details.st_ino) != (
        after.st_dev,
        after.st_ino,
    ):
        raise CorpusQueryError(
            "query_staging_unsafe", "stale query stage changed during inspection"
        )


def _reconcile_stale_query_stages(staging_parent: Path) -> int:
    if not shutil.rmtree.avoids_symlink_attacks:
        raise CorpusQueryError(
            "query_staging_unsafe",
            "descriptor-relative stale-stage cleanup is unavailable",
        )
    try:
        entries = sorted(os.scandir(str(staging_parent)), key=lambda item: item.name)
    except OSError as exc:
        raise CorpusQueryError(
            "query_staging_unsafe", "query staging root cannot be enumerated"
        ) from exc
    cleaned = 0
    for entry in entries:
        if not entry.name.startswith(".query-stage-"):
            raise CorpusQueryError(
                "query_staging_unsafe",
                "query staging root contains an unknown member",
            )
        stage = staging_parent / entry.name
        _remove_validated_query_stage(stage)
        cleaned += 1
    if cleaned:
        _fsync_directory(staging_parent)
    return cleaned


def _remove_validated_query_stage(stage: Path) -> None:
    if not shutil.rmtree.avoids_symlink_attacks:
        raise CorpusQueryError(
            "query_staging_unsafe",
            "descriptor-relative stale-stage cleanup is unavailable",
        )
    _validate_stale_query_stage(stage)
    shutil.rmtree(str(stage))
    if os.path.lexists(str(stage)):
        raise CorpusQueryError(
            "query_staging_cleanup_failed", "query stage remains after cleanup"
        )


def _validate_index_directory_layout(root: Path) -> None:
    try:
        members = {entry.name for entry in os.scandir(str(root))}
    except OSError as exc:
        raise CorpusQueryError("index_unsafe", "query index layout is unavailable") from exc
    if members != {"index.sqlite3", "receipt.json"}:
        raise CorpusQueryError("index_layout_invalid", "query index members are not closed")
    _file_hash(root / "index.sqlite3")
    _file_hash(root / "receipt.json")


def _reject_json_constant(value: str) -> None:
    raise ValueError("non-standard JSON constant: %s" % value)


def _read_json(path: Path) -> Dict[str, Any]:
    length, _ = _file_hash(path)
    if length > 32 * 1024 * 1024:
        raise CorpusQueryError("receipt_too_large", "query receipt exceeds its byte bound")
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError) as exc:
        raise CorpusQueryError("receipt_invalid", "query receipt is invalid JSON") from exc
    if not isinstance(value, dict):
        raise CorpusQueryError("receipt_invalid", "query receipt must be an object")
    return value


def _write_json(path: Path, value: Mapping[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = (canonical_json(value) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_EXCL if exclusive else os.O_TRUNC
    descriptor = os.open(str(path), flags, 0o600)
    try:
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise CorpusQueryError("write_stalled", "query receipt write stalled")
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_file(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(str(path), flags)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise CorpusQueryError("unsafe_file", "query file is not safely fsyncable")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise CorpusQueryError("index_unsafe", "query directory is unsafe")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _ensure_external_receipt(path: Path, receipt: Mapping[str, Any]) -> None:
    validated = _validate_query_receipt(receipt)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(
        ".%s.%s.tmp" % (path.name, validated["receipt_sha256"])
    )

    # The final index's embedded receipt is authoritative for this derivative
    # copy. A deterministic temporary name lets a retry close every crash
    # window without overwriting a different valid receipt.
    for _ in range(6):
        target_exists = path.exists() or path.is_symlink()
        temporary_exists = temporary.exists() or temporary.is_symlink()

        if temporary_exists:
            if temporary.is_symlink():
                raise CorpusQueryError(
                    "query_receipt_conflict", "query receipt temporary is unsafe"
                )
            temporary_stat = os.lstat(str(temporary))
            if not stat.S_ISREG(temporary_stat.st_mode):
                raise CorpusQueryError(
                    "query_receipt_conflict", "query receipt temporary is unsafe"
                )
            if target_exists and not path.is_symlink():
                target_stat = os.lstat(str(path))
                if (
                    stat.S_ISREG(target_stat.st_mode)
                    and target_stat.st_dev == temporary_stat.st_dev
                    and target_stat.st_ino == temporary_stat.st_ino
                ):
                    os.unlink(str(temporary))
                    _fsync_directory(path.parent)
                    continue
            if temporary_stat.st_nlink != 1:
                raise CorpusQueryError(
                    "query_receipt_conflict", "query receipt temporary is unsafe"
                )
            try:
                temporary_receipt = _validate_query_receipt(
                    _read_json(temporary), require_current_runtime=False
                )
            except CorpusQueryError:
                os.unlink(str(temporary))
                _fsync_directory(path.parent)
                continue
            if temporary_receipt != validated:
                raise CorpusQueryError(
                    "query_receipt_conflict", "persisted query receipt conflicts"
                )

        if target_exists:
            if path.is_symlink():
                raise CorpusQueryError(
                    "query_receipt_conflict", "persisted query receipt conflicts"
                )
            target_stat = os.lstat(str(path))
            if not stat.S_ISREG(target_stat.st_mode) or target_stat.st_nlink != 1:
                raise CorpusQueryError(
                    "query_receipt_conflict", "persisted query receipt is unsafe"
                )
            try:
                target_receipt = _validate_query_receipt(
                    _read_json(path), require_current_runtime=False
                )
            except CorpusQueryError:
                # A partial legacy/direct write is not an alternate authority.
                # Remove it only because the caller already supplied the
                # verified receipt embedded in the immutable final index.
                os.unlink(str(path))
                _fsync_directory(path.parent)
                continue
            if target_receipt != validated:
                raise CorpusQueryError(
                    "query_receipt_conflict", "persisted query receipt conflicts"
                )
            if temporary.exists():
                os.unlink(str(temporary))
                _fsync_directory(path.parent)
            _fsync_file(path)
            _fsync_directory(path.parent)
            return

        if not temporary_exists:
            _write_json(temporary, validated, exclusive=True)
            _fsync_directory(path.parent)
        else:
            _fsync_file(temporary)
            _fsync_directory(path.parent)
        try:
            os.link(str(temporary), str(path), follow_symlinks=False)
        except FileExistsError:
            continue
        _fsync_directory(path.parent)
        os.unlink(str(temporary))
        _fsync_directory(path.parent)
        _fsync_file(path)
        _fsync_directory(path.parent)
        return

    raise CorpusQueryError(
        "query_receipt_conflict", "query receipt publication did not converge"
    )


def validate_slice_receipt(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt must be an object")
    receipt = json.loads(canonical_json(value))
    required = {
        "schema_version",
        "projection_id",
        "status",
        "stable_content_sha256",
        "custody_receipt_sha256",
        "stable_content",
        "custody",
        "receipt_sha256",
    }
    if set(receipt) != required or receipt.get("schema_version") != SLICE_RECEIPT_SCHEMA:
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt fields are not closed")
    stable = receipt.get("stable_content")
    custody = receipt.get("custody")
    if (
        receipt.get("status") != "sealed"
        or not isinstance(stable, Mapping)
        or stable.get("schema_version") != SLICE_CONTENT_SCHEMA
        or receipt.get("stable_content_sha256") != _digest_json(stable)
        or not isinstance(custody, Mapping)
        or receipt.get("custody_receipt_sha256") != _digest_json(custody)
        or receipt.get("receipt_sha256") != _receipt_digest(receipt)
        or custody.get("stable_content_sha256") != receipt.get("stable_content_sha256")
    ):
        raise CorpusQueryError("slice_receipt_invalid", "slice receipt digests do not verify")
    boundary = stable.get("truth_and_inference_boundary")
    source = stable.get("source_identity")
    if (
        not isinstance(boundary, Mapping)
        or boundary.get("title_alignment_is_lexical_equivalence") is not False
        or boundary.get("accepted_for_teaching") is not False
        or not _closed_integer(boundary.get("discovery_eligible_rows"))
        or boundary.get("discovery_eligible_rows") != 0
        or not isinstance(source, Mapping)
        or source.get("truth_boundary") != TRUTH_BOUNDARY
    ):
        raise CorpusQueryError("slice_truth_invalid", "slice truth boundary was weakened")
    return receipt


def legacy_query_index_directory(
    state_root: Union[str, Path], receipt: Mapping[str, Any]
) -> Path:
    """Derive the profile path after validating the complete receipt semantics."""

    validated = _validate_query_receipt(receipt)
    stable_digest = validated["stable_content_sha256"]
    receipt_schema = validated["schema"]
    canonical_root = Path(
        os.path.realpath(
            os.path.abspath(os.fspath(Path(state_root).expanduser()))
        )
    )
    root = canonical_root / "wikidict-query-core" / "indexes"
    if receipt_schema in {QUERY_RECEIPT_SCHEMA_V3, QUERY_RECEIPT_SCHEMA_V4}:
        strategy_digest = validated["build_strategy_sha256"]
        root = (
            root
            / "low-peak"
            / "v1"
            / "strategies"
            / "sha256"
            / strategy_digest[:2]
            / strategy_digest
            / "snapshots"
        )
    elif receipt_schema == QUERY_RECEIPT_SCHEMA_V2:
        profile_digest = validated["storage_profile_sha256"]
        root = (
            root
            / "v2"
            / "profiles"
            / "sha256"
            / profile_digest[:2]
            / profile_digest
            / "snapshots"
        )
    return root / "sha256" / stable_digest[:2] / stable_digest


def legacy_query_receipt_path(
    state_root: Union[str, Path], receipt: Mapping[str, Any]
) -> Path:
    """Derive the external receipt path from a fully validated receipt."""

    validated = _validate_query_receipt(receipt)
    stable_digest = validated["stable_content_sha256"]
    canonical_root = Path(
        os.path.realpath(
            os.path.abspath(os.fspath(Path(state_root).expanduser()))
        )
    )
    root = canonical_root / "receipts" / "query"
    if validated["schema"] in {
        QUERY_RECEIPT_SCHEMA_V3,
        QUERY_RECEIPT_SCHEMA_V4,
    }:
        strategy_digest = validated["build_strategy_sha256"]
        root = (
            root
            / "low-peak"
            / "v1"
            / "strategies"
            / "sha256"
            / strategy_digest[:2]
            / strategy_digest
        )
    elif validated["schema"] == QUERY_RECEIPT_SCHEMA_V2:
        profile_digest = validated["storage_profile_sha256"]
        root = (
            root
            / "v2"
            / "profiles"
            / "sha256"
            / profile_digest[:2]
            / profile_digest
        )
    return root / (stable_digest + ".json")


def _schema_v1(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA application_id=1212961097;
        PRAGMA user_version=1;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE entries(
          snapshot_id TEXT NOT NULL,
          row_id TEXT PRIMARY KEY,
          file_import_id TEXT NOT NULL,
          file_id TEXT NOT NULL,
          source_path TEXT NOT NULL,
          source_revision TEXT NOT NULL,
          line_number INTEGER NOT NULL,
          row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
          source_language TEXT NOT NULL,
          target_language TEXT,
          source_bytes BLOB NOT NULL,
          target_bytes BLOB,
          source_sha256 TEXT NOT NULL,
          target_sha256 TEXT,
          classification TEXT NOT NULL,
          semantic_eligibility TEXT NOT NULL,
          namespace_status TEXT NOT NULL,
          semantic_status TEXT NOT NULL,
          evidence_source TEXT NOT NULL,
          discovery_eligible INTEGER NOT NULL CHECK(discovery_eligible=0),
          uncertainty TEXT NOT NULL
        );
        CREATE INDEX entries_exact_idx ON entries(
          snapshot_id,source_language,target_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_exact_all_idx ON entries(
          snapshot_id,source_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_idx ON entries(
          snapshot_id,source_language,target_language,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_all_idx ON entries(
          snapshot_id,source_language,source_bytes,row_id
        );
        CREATE INDEX entries_target_idx ON entries(
          snapshot_id,source_language,target_language,target_bytes,source_bytes,row_id
        ) WHERE row_kind='pair';
        CREATE INDEX entries_direction_idx ON entries(
          snapshot_id,source_language,target_language,row_id
        );
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


def _schema_v2(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA application_id=1212961097;
        PRAGMA user_version=2;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE entries(
          snapshot_id TEXT NOT NULL,
          row_id TEXT PRIMARY KEY,
          file_import_id TEXT NOT NULL,
          file_id TEXT NOT NULL,
          source_path TEXT NOT NULL,
          source_revision TEXT NOT NULL,
          line_number INTEGER NOT NULL,
          row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
          source_language TEXT NOT NULL,
          target_language TEXT,
          source_bytes BLOB NOT NULL,
          target_bytes BLOB,
          source_sha256 TEXT NOT NULL,
          target_sha256 TEXT,
          classification TEXT NOT NULL,
          semantic_eligibility TEXT NOT NULL
        );
        CREATE INDEX entries_exact_idx ON entries(
          snapshot_id,source_language,target_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_exact_all_idx ON entries(
          snapshot_id,source_language,source_sha256,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_idx ON entries(
          snapshot_id,source_language,target_language,source_bytes,row_id
        );
        CREATE INDEX entries_prefix_all_idx ON entries(
          snapshot_id,source_language,source_bytes,row_id
        );
        CREATE INDEX entries_target_idx ON entries(
          snapshot_id,source_language,target_language,target_bytes,source_bytes,row_id
        ) WHERE row_kind='pair';
        CREATE INDEX entries_direction_idx ON entries(
          snapshot_id,source_language,target_language,row_id
        );
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


def _low_peak_schema_v1(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA application_id=1212961097;
        PRAGMA user_version=1;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        PRAGMA temp_store=FILE;
        CREATE TABLE entries(
          snapshot_id TEXT NOT NULL,
          row_id TEXT PRIMARY KEY,
          file_import_id TEXT NOT NULL,
          file_id TEXT NOT NULL,
          source_path TEXT NOT NULL,
          source_revision TEXT NOT NULL,
          line_number INTEGER NOT NULL,
          row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
          source_language TEXT NOT NULL,
          target_language TEXT,
          source_bytes BLOB NOT NULL,
          target_bytes BLOB,
          source_sha256 TEXT NOT NULL,
          target_sha256 TEXT,
          classification TEXT NOT NULL,
          semantic_eligibility TEXT NOT NULL,
          namespace_status TEXT NOT NULL,
          semantic_status TEXT NOT NULL,
          evidence_source TEXT NOT NULL,
          discovery_eligible INTEGER NOT NULL CHECK(discovery_eligible=0),
          uncertainty TEXT NOT NULL
        );
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


def _low_peak_schema_v2(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA application_id=1212961097;
        PRAGMA user_version=2;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        PRAGMA foreign_keys=ON;
        PRAGMA temp_store=FILE;
        CREATE TABLE entries(
          snapshot_id TEXT NOT NULL,
          row_id TEXT PRIMARY KEY,
          file_import_id TEXT NOT NULL,
          file_id TEXT NOT NULL,
          source_path TEXT NOT NULL,
          source_revision TEXT NOT NULL,
          line_number INTEGER NOT NULL,
          row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
          source_language TEXT NOT NULL,
          target_language TEXT,
          source_bytes BLOB NOT NULL,
          target_bytes BLOB,
          source_sha256 TEXT NOT NULL,
          target_sha256 TEXT,
          classification TEXT NOT NULL,
          semantic_eligibility TEXT NOT NULL
        );
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


_LOW_PEAK_INDEX_DEFINITIONS = (
    (
        "entries_exact_idx",
        """CREATE INDEX entries_exact_idx ON entries(
          snapshot_id,source_language,target_language,source_sha256,source_bytes,row_id
        )""",
    ),
    (
        "entries_exact_all_idx",
        """CREATE INDEX entries_exact_all_idx ON entries(
          snapshot_id,source_language,source_sha256,source_bytes,row_id
        )""",
    ),
    (
        "entries_prefix_idx",
        """CREATE INDEX entries_prefix_idx ON entries(
          snapshot_id,source_language,target_language,source_bytes,row_id
        )""",
    ),
    (
        "entries_prefix_all_idx",
        """CREATE INDEX entries_prefix_all_idx ON entries(
          snapshot_id,source_language,source_bytes,row_id
        )""",
    ),
    (
        "entries_target_idx",
        """CREATE INDEX entries_target_idx ON entries(
          snapshot_id,source_language,target_language,target_bytes,source_bytes,row_id
        ) WHERE row_kind='pair'""",
    ),
    (
        "entries_direction_idx",
        """CREATE INDEX entries_direction_idx ON entries(
          snapshot_id,source_language,target_language,row_id
        )""",
    ),
)


def _low_peak_schema(connection: sqlite3.Connection, storage_profile: str) -> None:
    if storage_profile == QUERY_STORAGE_PROFILE_V1:
        _low_peak_schema_v1(connection)
    elif storage_profile == QUERY_STORAGE_PROFILE_V2:
        _low_peak_schema_v2(connection)
    else:
        raise CorpusQueryError(
            "storage_profile_invalid", "query storage profile is invalid"
        )


def _validate_low_peak_connection_policy(
    connection: sqlite3.Connection,
) -> None:
    journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    synchronous = int(connection.execute("PRAGMA synchronous").fetchone()[0])
    temporary_store = int(connection.execute("PRAGMA temp_store").fetchone()[0])
    if (
        journal_mode.lower() != "delete"
        or synchronous != 2
        or temporary_store != 1
    ):
        raise CorpusQueryError(
            "query_build_policy_invalid",
            "low-peak SQLite connection policy is unavailable",
        )


def _build_low_peak_indexes(
    connection: sqlite3.Connection,
    progress: Callable[[], None],
) -> None:
    if tuple(name for name, _statement in _LOW_PEAK_INDEX_DEFINITIONS) != (
        _LOW_PEAK_INDEX_ORDER
    ):
        raise CorpusQueryError(
            "query_build_contract_invalid",
            "low-peak query index order differs from its closed identity",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        for _name, statement in _LOW_PEAK_INDEX_DEFINITIONS:
            connection.execute(statement)
            progress()
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _vacuum_legacy_index(connection: sqlite3.Connection) -> None:
    connection.execute("VACUUM")


def _schema(connection: sqlite3.Connection, storage_profile: str) -> None:
    if storage_profile == QUERY_STORAGE_PROFILE_V1:
        _schema_v1(connection)
    elif storage_profile == QUERY_STORAGE_PROFILE_V2:
        _schema_v2(connection)
    else:
        raise CorpusQueryError("storage_profile_invalid", "query storage profile is invalid")


def _schema_fingerprint(connection: sqlite3.Connection) -> str:
    rows = [
        list(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name,tbl_name,sql"
        )
    ]
    return _digest_json(rows)


_EXPECTED_SCHEMA_FINGERPRINTS: Dict[str, str] = {}


def _expected_schema_fingerprint(storage_profile: str) -> str:
    cached = _EXPECTED_SCHEMA_FINGERPRINTS.get(storage_profile)
    if cached is not None:
        return cached
    if storage_profile not in {QUERY_STORAGE_PROFILE_V1, QUERY_STORAGE_PROFILE_V2}:
        raise CorpusQueryError("storage_profile_invalid", "query storage profile is invalid")
    connection = sqlite3.connect(":memory:")
    try:
        _schema(connection, storage_profile)
        fingerprint = _schema_fingerprint(connection)
    finally:
        connection.close()
    if (
        storage_profile == QUERY_STORAGE_PROFILE_V2
        and fingerprint != QUERY_SCHEMA_FINGERPRINT_V2
    ):
        raise CorpusQueryError(
            "query_schema_contract_invalid",
            "compact query DDL differs from its pinned schema fingerprint",
        )
    _EXPECTED_SCHEMA_FINGERPRINTS[storage_profile] = fingerprint
    return fingerprint


def _closed_integer(value: Any, *, minimum: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _validate_topology_summary(value: Any, languages: Sequence[str]) -> None:
    fields = {
        "ordered_direction_count",
        "available_direction_count",
        "resource_debt_direction_count",
        "unordered_pair_count",
        "reciprocal_unordered_pair_count",
        "one_way_unordered_pair_count",
        "absent_unordered_pair_count",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise CorpusQueryError("query_receipt_invalid", "query topology summary is invalid")
    if any(not _closed_integer(value[field]) for field in fields):
        raise CorpusQueryError("query_receipt_invalid", "query topology counts are invalid")
    language_count = len(languages)
    ordered = language_count * max(0, language_count - 1)
    unordered = ordered // 2
    if (
        value["ordered_direction_count"] != ordered
        or value["unordered_pair_count"] != unordered
        or value["available_direction_count"]
        + value["resource_debt_direction_count"]
        != ordered
        or value["available_direction_count"]
        != 2 * value["reciprocal_unordered_pair_count"]
        + value["one_way_unordered_pair_count"]
        or value["resource_debt_direction_count"]
        != value["one_way_unordered_pair_count"]
        + 2 * value["absent_unordered_pair_count"]
        or value["reciprocal_unordered_pair_count"]
        + value["one_way_unordered_pair_count"]
        + value["absent_unordered_pair_count"]
        != unordered
    ):
        raise CorpusQueryError(
            "query_receipt_invalid", "query topology relationships do not close"
        )


def _validate_sqlite_runtime(
    value: Any, *, require_current_runtime: bool = True
) -> Dict[str, Any]:
    fields = {"schema", "library_version", "source_id", "compile_options"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise CorpusQueryError("query_runtime_invalid", "query SQLite runtime is invalid")
    options = value.get("compile_options")
    if (
        value.get("schema") != "hapa.language.sqlite-runtime.v1"
        or not isinstance(value.get("library_version"), str)
        or not value.get("library_version")
        or not isinstance(value.get("source_id"), str)
        or not value.get("source_id")
        or not isinstance(options, list)
        or not options
        or any(not isinstance(item, str) or not item for item in options)
        or options != sorted(set(options))
    ):
        raise CorpusQueryError("query_runtime_invalid", "query SQLite runtime is invalid")
    runtime = json.loads(canonical_json(value))
    if require_current_runtime and runtime != _current_sqlite_runtime():
        raise CorpusQueryError(
            "query_runtime_mismatch", "query index SQLite runtime differs from this process"
        )
    return runtime


def _validate_query_receipt(
    value: Any, *, require_current_runtime: bool = True
) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CorpusQueryError("query_receipt_invalid", "query receipt must be an object")
    try:
        receipt = json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise CorpusQueryError(
            "query_receipt_invalid", "query receipt is not canonical JSON"
        ) from exc
    schema = receipt.get("schema")
    if schema == QUERY_RECEIPT_SCHEMA_V1:
        fields = _V1_RECEIPT_FIELDS
        storage_profile = QUERY_STORAGE_PROFILE_V1
        user_version = QUERY_USER_VERSION_V1
        low_peak = False
    elif schema == QUERY_RECEIPT_SCHEMA_V2:
        fields = _V2_RECEIPT_FIELDS
        storage_profile = QUERY_STORAGE_PROFILE_V2
        user_version = QUERY_USER_VERSION_V2
        low_peak = False
    elif schema == QUERY_RECEIPT_SCHEMA_V3:
        fields = _V3_RECEIPT_FIELDS
        storage_profile = QUERY_STORAGE_PROFILE_V1
        user_version = QUERY_USER_VERSION_V1
        low_peak = True
    elif schema == QUERY_RECEIPT_SCHEMA_V4:
        fields = _V4_RECEIPT_FIELDS
        storage_profile = QUERY_STORAGE_PROFILE_V2
        user_version = QUERY_USER_VERSION_V2
        low_peak = True
    else:
        raise CorpusQueryError("query_receipt_invalid", "query receipt schema is unsupported")
    if set(receipt) != fields:
        raise CorpusQueryError("query_receipt_invalid", "query receipt fields are not closed")
    digest_fields = {
        "stable_content_sha256",
        "custody_receipt_sha256",
        "slice_receipt_sha256",
        "index_content_sha256",
        "database_sha256",
        "schema_fingerprint",
        "coverage_sha256",
        "fixtures_sha256",
        "receipt_sha256",
    }
    if schema == QUERY_RECEIPT_SCHEMA_V1:
        digest_fields.add("corpus_digest")
    elif schema in {QUERY_RECEIPT_SCHEMA_V2, QUERY_RECEIPT_SCHEMA_V4}:
        digest_fields.add("storage_profile_sha256")
    if low_peak:
        digest_fields.add("build_strategy_sha256")
    if any(
        not isinstance(receipt.get(field), str)
        or _DIGEST_RE.fullmatch(receipt[field]) is None
        for field in digest_fields
    ):
        raise CorpusQueryError("query_receipt_invalid", "query receipt digest is invalid")
    stable_digest = receipt["stable_content_sha256"]
    snapshot_id = "urn:hapa:language:wikidict-snapshot:legacy:sha256:" + stable_digest
    languages = receipt.get("languages")
    if (
        receipt["receipt_sha256"] != _receipt_digest(receipt)
        or receipt.get("snapshot_id") != snapshot_id
        or receipt.get("snapshot_kind") != "legacy_slice"
        or not _closed_integer(receipt.get("sqlite_application_id"), minimum=1)
        or receipt.get("sqlite_application_id") != QUERY_APPLICATION_ID
        or not _closed_integer(receipt.get("sqlite_user_version"), minimum=1)
        or receipt.get("sqlite_user_version") != user_version
        or receipt.get("schema_fingerprint")
        != _expected_schema_fingerprint(storage_profile)
        or not _closed_integer(receipt.get("row_count"))
        or not _closed_integer(receipt.get("database_bytes"), minimum=1)
        or not isinstance(languages, list)
        or not languages
        or any(
            not isinstance(language, str) or _LANGUAGE_RE.fullmatch(language) is None
            for language in languages
        )
        or len(languages) != len(set(languages))
        or receipt.get("truth_boundary") != TRUTH_BOUNDARY
        or receipt.get("coverage_truth") != COVERAGE_TRUTH
        or receipt.get("accepted_for_teaching") is not False
        or not _closed_integer(receipt.get("discovery_eligible_rows"))
        or receipt.get("discovery_eligible_rows") != 0
    ):
        raise CorpusQueryError("query_receipt_invalid", "query receipt semantics are invalid")
    _validate_topology_summary(receipt.get("topology_summary"), languages)
    if schema == QUERY_RECEIPT_SCHEMA_V1:
        if not isinstance(receipt.get("built_at"), str) or not receipt["built_at"]:
            raise CorpusQueryError("query_receipt_invalid", "legacy build time is invalid")
    elif schema == QUERY_RECEIPT_SCHEMA_V2:
        runtime = _validate_sqlite_runtime(
            receipt.get("sqlite_runtime"),
            require_current_runtime=require_current_runtime,
        )
        if (
            receipt.get("storage_profile") != QUERY_STORAGE_PROFILE_V2
            or canonical_json(receipt.get("invariant_policy"))
            != canonical_json(_compact_invariant_policy())
            or receipt.get("storage_profile_sha256")
            != _storage_profile_sha256(runtime)
        ):
            raise CorpusQueryError(
                "query_invariant_invalid", "compact query storage policy is invalid"
            )
    else:
        runtime = _validate_sqlite_runtime(
            receipt.get("sqlite_runtime"),
            require_current_runtime=require_current_runtime,
        )
        expected_strategy = _low_peak_build_strategy_policy(
            storage_profile, runtime
        )
        if (
            receipt.get("storage_profile") != storage_profile
            or canonical_json(receipt.get("build_strategy"))
            != canonical_json(expected_strategy)
            or receipt.get("build_strategy_sha256")
            != _digest_json(expected_strategy)
        ):
            raise CorpusQueryError(
                "query_build_strategy_invalid",
                "low-peak query build strategy identity is invalid",
            )
        if schema == QUERY_RECEIPT_SCHEMA_V4 and (
            canonical_json(receipt.get("invariant_policy"))
            != canonical_json(_compact_invariant_policy())
            or receipt.get("storage_profile_sha256")
            != _storage_profile_sha256(runtime)
        ):
            raise CorpusQueryError(
                "query_invariant_invalid", "compact query storage policy is invalid"
            )
    return receipt


def _entry_basis(
    row: Sequence[Any], invariant_policy: Optional[Mapping[str, Any]] = None
) -> List[Any]:
    basis = [
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        int(row[5]),
        row[6],
        row[7],
        row[8],
        bytes(row[9]).hex(),
        None if row[10] is None else bytes(row[10]).hex(),
        row[11],
        row[12],
        row[13],
        row[14],
    ]
    if invariant_policy is None:
        basis.extend((row[15], row[16]))
    else:
        row_kind = str(row[6])
        statuses = invariant_policy["semantic_status_by_row_kind"]
        basis.extend((invariant_policy["namespace_status"], statuses[row_kind]))
    return basis


def _validate_compact_source_row(row: Sequence[Any]) -> None:
    policy = _compact_invariant_policy()
    row_kind = str(row[6])
    semantic_statuses = policy["semantic_status_by_row_kind"]
    if (
        row_kind not in semantic_statuses
        or str(row[15]) != policy["namespace_status"]
        or str(row[16]) != semantic_statuses[row_kind]
    ):
        raise CorpusQueryError(
            "query_invariant_mismatch",
            "source row disagrees with the compact query invariant policy",
        )


def _index_content_digest(
    connection: sqlite3.Connection,
    user_version: int,
    invariant_policy: Optional[Mapping[str, Any]] = None,
) -> Tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    if user_version == QUERY_USER_VERSION_V1:
        statement = """
        SELECT row_id,file_import_id,file_id,source_path,source_revision,line_number,row_kind,
               source_language,target_language,source_bytes,target_bytes,
               source_sha256,target_sha256,classification,
               semantic_eligibility,namespace_status,semantic_status
        FROM entries ORDER BY row_id
        """
    elif user_version == QUERY_USER_VERSION_V2 and invariant_policy is not None:
        statement = """
        SELECT row_id,file_import_id,file_id,source_path,source_revision,line_number,row_kind,
               source_language,target_language,source_bytes,target_bytes,
               source_sha256,target_sha256,classification,semantic_eligibility
        FROM entries ORDER BY row_id
        """
    else:
        raise CorpusQueryError("query_schema_invalid", "query index version is unsupported")
    for row in connection.execute(statement):
        basis = _entry_basis(
            row, invariant_policy if user_version == QUERY_USER_VERSION_V2 else None
        )
        digest.update((canonical_json(basis) + "\n").encode("utf-8"))
        count += 1
    return digest.hexdigest(), count


class LegacyQueryIndexBuilder:
    """Build one immutable query sidecar from a sealed legacy corpus cut."""

    def __init__(
        self,
        state_root: Union[str, Path],
        corpus: CorpusStore,
        slice_receipt: Mapping[str, Any],
        *,
        storage_profile: str = QUERY_STORAGE_PROFILE_V1,
        build_strategy: str = QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
        progress: Optional[Callable[[], None]] = None,
    ) -> None:
        requested_root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
        if requested_root.is_symlink() or not requested_root.is_dir():
            raise CorpusQueryError("state_unsafe", "query state root must be a real directory")
        self.state_root = Path(os.path.realpath(str(requested_root)))
        if corpus.state_root != self.state_root:
            if not isinstance(corpus, ReadOnlyCorpusStore):
                raise CorpusQueryError("state_mismatch", "corpus and query state roots differ")
        elif isinstance(corpus, ReadOnlyCorpusStore):
            raise CorpusQueryError(
                "source_output_overlap",
                "an immutable external corpus source needs a separate query output root",
            )
        self.corpus = corpus
        self.slice = validate_slice_receipt(slice_receipt)
        if storage_profile not in {
            QUERY_STORAGE_PROFILE_V1,
            QUERY_STORAGE_PROFILE_V2,
        }:
            raise CorpusQueryError(
                "storage_profile_invalid", "query storage profile is invalid"
            )
        if build_strategy not in {
            QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
            QUERY_BUILD_STRATEGY_LOW_PEAK,
        }:
            raise CorpusQueryError(
                "build_strategy_invalid", "query build strategy is invalid"
            )
        self.storage_profile = storage_profile
        self.build_strategy = build_strategy
        self.progress = progress
        indexes = self.state_root / "wikidict-query-core" / "indexes"
        self.storage_profile_sha256: Optional[str] = None
        self.build_strategy_policy: Optional[Dict[str, Any]] = None
        self.build_strategy_sha256: Optional[str] = None
        runtime: Optional[Dict[str, Any]] = None
        if (
            storage_profile == QUERY_STORAGE_PROFILE_V2
            or build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK
        ):
            runtime = _current_sqlite_runtime()
        if storage_profile == QUERY_STORAGE_PROFILE_V2:
            self.storage_profile_sha256 = _storage_profile_sha256(runtime)
        if build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
            assert runtime is not None
            self.build_strategy_policy = _low_peak_build_strategy_policy(
                storage_profile, runtime
            )
            self.build_strategy_sha256 = _digest_json(
                self.build_strategy_policy
            )
            self.root = (
                indexes
                / "low-peak"
                / "v1"
                / "strategies"
                / "sha256"
                / self.build_strategy_sha256[:2]
                / self.build_strategy_sha256
                / "snapshots"
                / "sha256"
            )
        elif storage_profile == QUERY_STORAGE_PROFILE_V1:
            self.root = indexes / "sha256"
        else:
            assert self.storage_profile_sha256 is not None
            self.root = (
                indexes
                / "v2"
                / "profiles"
                / "sha256"
                / self.storage_profile_sha256[:2]
                / self.storage_profile_sha256
                / "snapshots"
                / "sha256"
            )

    def build(self) -> Dict[str, Any]:
        stable_digest = str(self.slice["stable_content_sha256"])
        snapshot_id = "urn:hapa:language:wikidict-snapshot:legacy:sha256:" + stable_digest
        final = self.root / stable_digest[:2] / stable_digest
        receipt_root = self.state_root / "receipts" / "query"
        if self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
            assert self.build_strategy_sha256 is not None
            receipt_root = (
                receipt_root
                / "low-peak"
                / "v1"
                / "strategies"
                / "sha256"
                / self.build_strategy_sha256[:2]
                / self.build_strategy_sha256
            )
        elif self.storage_profile == QUERY_STORAGE_PROFILE_V2:
            assert self.storage_profile_sha256 is not None
            receipt_root = (
                receipt_root
                / "v2"
                / "profiles"
                / "sha256"
                / self.storage_profile_sha256[:2]
                / self.storage_profile_sha256
            )
        receipt_path = receipt_root / (stable_digest + ".json")
        if self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
            expected_receipt_schema = (
                QUERY_RECEIPT_SCHEMA_V3
                if self.storage_profile == QUERY_STORAGE_PROFILE_V1
                else QUERY_RECEIPT_SCHEMA_V4
            )
        else:
            expected_receipt_schema = (
                QUERY_RECEIPT_SCHEMA_V1
                if self.storage_profile == QUERY_STORAGE_PROFILE_V1
                else QUERY_RECEIPT_SCHEMA_V2
            )

        def receipt_binds_request(receipt: Mapping[str, Any]) -> bool:
            return (
                receipt.get("schema") == expected_receipt_schema
                and receipt.get("stable_content_sha256") == stable_digest
                and receipt.get("custody_receipt_sha256")
                == self.slice["custody_receipt_sha256"]
                and receipt.get("slice_receipt_sha256")
                == self.slice["receipt_sha256"]
                and (
                    self.storage_profile == QUERY_STORAGE_PROFILE_V1
                    or receipt.get("storage_profile_sha256")
                    == self.storage_profile_sha256
                )
                and (
                    self.build_strategy == QUERY_BUILD_STRATEGY_LEGACY_VACUUM
                    or receipt.get("build_strategy_sha256")
                    == self.build_strategy_sha256
                )
            )

        if final.exists() or final.is_symlink():
            index = LegacySnapshotIndex(final)
            try:
                receipt = index.receipt
                if (
                    index.storage_profile != self.storage_profile
                    or not receipt_binds_request(receipt)
                    or legacy_query_index_directory(self.state_root, receipt) != final
                ):
                    raise CorpusQueryError(
                        "query_index_conflict",
                        "existing query index does not bind the requested profile and slice",
                    )
            finally:
                index.close()
            _ensure_external_receipt(receipt_path, receipt)
            return receipt
        prior_receipt = None
        if receipt_path.exists() or receipt_path.is_symlink():
            prior_receipt = _validate_query_receipt(_read_json(receipt_path))
            if (
                not receipt_binds_request(prior_receipt)
                or legacy_query_receipt_path(self.state_root, prior_receipt)
                != receipt_path
            ):
                raise CorpusQueryError(
                    "query_receipt_conflict", "persisted query receipt conflicts"
                )
        source_identity = self.slice["stable_content"]["source_identity"]
        import_run_id = _text(source_identity.get("import_run_id"), "import_run_id")
        expected_rows = int(
            self.slice["stable_content"]["inventory_summary"]["physical_row_count"]
        )
        stable = self.slice["stable_content"]
        staging_parent = self.state_root / "wikidict-query-core" / "staging"
        staging_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging_lock: Optional[int] = _acquire_query_staging_lock(
            staging_parent
        )

        def release_staging_lock() -> None:
            nonlocal staging_lock
            if staging_lock is not None:
                descriptor = staging_lock
                staging_lock = None
                _release_query_staging_lock(descriptor)

        try:
            _reconcile_stale_query_stages(staging_parent)
            if final.exists() or final.is_symlink():
                release_staging_lock()
                return self.build()
            stage = Path(
                tempfile.mkdtemp(
                    prefix=".query-stage-", dir=str(staging_parent)
                )
            )
        except BaseException:
            release_staging_lock()
            raise
        database = stage / "index.sqlite3"
        try:
            target = sqlite3.connect(str(database), isolation_level=None)
        except BaseException:
            try:
                if os.path.lexists(str(stage)):
                    _remove_validated_query_stage(stage)
            finally:
                release_staging_lock()
            raise
        source: Optional[sqlite3.Connection] = None
        progress_failure: List[BaseException] = []

        def report_progress() -> None:
            if self.progress is not None:
                self.progress()

        def sqlite_progress() -> int:
            try:
                report_progress()
            except BaseException as exc:
                if not progress_failure:
                    progress_failure.append(exc)
                return 1
            return 0

        target.set_progress_handler(sqlite_progress, SQLITE_PROGRESS_OPCODES)
        try:
            report_progress()
            source = self.corpus.connect()
            if self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
                _low_peak_schema(target, self.storage_profile)
                _validate_low_peak_connection_policy(target)
            else:
                _schema(target, self.storage_profile)
            sqlite_runtime = _sqlite_runtime(target)
            if (
                self.storage_profile == QUERY_STORAGE_PROFILE_V2
                and _storage_profile_sha256(sqlite_runtime)
                != self.storage_profile_sha256
            ):
                raise CorpusQueryError(
                    "query_runtime_changed",
                    "query SQLite runtime changed after profile addressing",
                )
            if (
                self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK
                and _low_peak_build_strategy_sha256(
                    self.storage_profile, sqlite_runtime
                )
                != self.build_strategy_sha256
            ):
                raise CorpusQueryError(
                    "query_runtime_changed",
                    "query SQLite runtime changed after strategy addressing",
                )
            target.execute("BEGIN IMMEDIATE")
            cursor = source.execute(
                """
                SELECT r.source_row_id,r.file_import_id,r.file_id,
                       d.source_path,d.source_revision,r.line_number,
                       r.row_kind,r.source_language,r.target_language,
                       r.source_text_utf8,r.target_text_utf8,
                       r.source_text_sha256,r.target_text_sha256,
                       r.classification,r.semantic_eligibility,
                       r.namespace_status,r.semantic_status
                FROM source_rows r
                JOIN file_imports f ON f.file_import_id=r.file_import_id
                JOIN dataset_files d ON d.file_id=r.file_id
                WHERE f.import_run_id=?
                ORDER BY r.source_row_id
                """,
                (import_run_id,),
            )
            inserted = 0
            digest = hashlib.sha256()
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                values = []
                for row in rows:
                    basis = _entry_basis(row)
                    digest.update((canonical_json(basis) + "\n").encode("utf-8"))
                    common = (
                        snapshot_id,
                        row[0],
                        row[1],
                        row[2],
                        row[3],
                        row[4],
                        int(row[5]),
                        row[6],
                        row[7],
                        row[8],
                        bytes(row[9]),
                        None if row[10] is None else bytes(row[10]),
                        row[11],
                        row[12],
                        row[13],
                        row[14],
                    )
                    if self.storage_profile == QUERY_STORAGE_PROFILE_V1:
                        values.append(
                            common
                            + (
                                row[15],
                                row[16],
                                "wikidict_legacy_exact_source_row",
                                0,
                                "numeric_namespace_unknown_and_title_alignment_not_lexical_equivalence",
                            )
                        )
                    else:
                        _validate_compact_source_row(row)
                        values.append(common)
                target.executemany(
                    (
                        "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                        if self.storage_profile == QUERY_STORAGE_PROFILE_V1
                        else "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    ),
                    values,
                )
                inserted += len(values)
                report_progress()
            if inserted != expected_rows:
                raise CorpusQueryError(
                    "slice_row_count_mismatch", "query index row count differs from slice seal"
                )
            content_digest = digest.hexdigest()
            metadata = {
                "schema": (
                    QUERY_INDEX_SCHEMA_V1
                    if self.storage_profile == QUERY_STORAGE_PROFILE_V1
                    else QUERY_INDEX_SCHEMA_V2
                ),
                "snapshot_id": snapshot_id,
                "stable_content_sha256": stable_digest,
                "index_content_sha256": content_digest,
            }
            if self.storage_profile == QUERY_STORAGE_PROFILE_V2:
                metadata.update(
                    {
                        "canonical_schema_fingerprint": _expected_schema_fingerprint(
                            QUERY_STORAGE_PROFILE_V2
                        ),
                        "coverage_sha256": str(stable["topology"]["coverage_sha256"]),
                        "coverage_truth": COVERAGE_TRUTH,
                        "fixtures_sha256": str(
                            stable["offline_fixtures"]["fixtures_sha256"]
                        ),
                        "invariant_policy": canonical_json(_compact_invariant_policy()),
                        "languages": canonical_json(list(stable["registry"]["languages"])),
                        "sqlite_runtime": canonical_json(sqlite_runtime),
                        "storage_profile_sha256": _storage_profile_sha256(sqlite_runtime),
                        "topology_summary": canonical_json(stable["topology"]["summary"]),
                    }
                )
            target.executemany(
                "INSERT INTO metadata(key,value) VALUES (?,?)", sorted(metadata.items())
            )
            target.commit()
            if self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
                _build_low_peak_indexes(target, report_progress)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CorpusQueryError("index_integrity_failed", "query index integrity failed")
            schema_digest = _schema_fingerprint(target)
            if schema_digest != _expected_schema_fingerprint(self.storage_profile):
                raise CorpusQueryError(
                    "query_schema_invalid", "built query schema is not canonical"
                )
            report_progress()
            if self.build_strategy == QUERY_BUILD_STRATEGY_LEGACY_VACUUM:
                _vacuum_legacy_index(target)
                report_progress()
        except BaseException as exc:
            try:
                target.rollback()
            except sqlite3.Error:
                pass
            close_failure: Optional[BaseException] = None
            for connection in (target, source):
                if connection is None:
                    continue
                try:
                    connection.close()
                except BaseException as close_exc:
                    if close_failure is None:
                        close_failure = close_exc
            try:
                if os.path.lexists(str(stage)):
                    _remove_validated_query_stage(stage)
            finally:
                release_staging_lock()
            if progress_failure:
                raise progress_failure[0] from exc
            if close_failure is not None:
                raise close_failure from exc
            raise
        close_failure = None
        for connection in (target, source):
            if connection is None:
                continue
            try:
                connection.close()
            except BaseException as exc:
                if close_failure is None:
                    close_failure = exc
        if close_failure is not None:
            try:
                if os.path.lexists(str(stage)):
                    _remove_validated_query_stage(stage)
            finally:
                release_staging_lock()
            raise close_failure
        published = False
        try:
            os.chmod(str(database), 0o600)
            database_bytes, database_sha256 = _file_hash(database)
            receipt_basis = {
                "schema": expected_receipt_schema,
                "snapshot_id": snapshot_id,
                "snapshot_kind": "legacy_slice",
                "stable_content_sha256": stable_digest,
                "custody_receipt_sha256": self.slice["custody_receipt_sha256"],
                "slice_receipt_sha256": self.slice["receipt_sha256"],
                "index_content_sha256": content_digest,
                "row_count": inserted,
                "database_bytes": database_bytes,
                "database_sha256": database_sha256,
                "sqlite_application_id": QUERY_APPLICATION_ID,
                "sqlite_user_version": (
                    QUERY_USER_VERSION_V1
                    if self.storage_profile == QUERY_STORAGE_PROFILE_V1
                    else QUERY_USER_VERSION_V2
                ),
                "schema_fingerprint": schema_digest,
                "languages": list(stable["registry"]["languages"]),
                "coverage_sha256": stable["topology"]["coverage_sha256"],
                "fixtures_sha256": stable["offline_fixtures"]["fixtures_sha256"],
                "topology_summary": stable["topology"]["summary"],
                "truth_boundary": TRUTH_BOUNDARY,
                "coverage_truth": COVERAGE_TRUTH,
                "accepted_for_teaching": False,
                "discovery_eligible_rows": 0,
            }
            if (
                self.build_strategy == QUERY_BUILD_STRATEGY_LEGACY_VACUUM
                and self.storage_profile == QUERY_STORAGE_PROFILE_V1
            ):
                receipt_basis["corpus_digest"] = self.corpus.corpus_digest()
                receipt_basis["built_at"] = (
                    prior_receipt.get("built_at")
                    if prior_receipt is not None
                    else utc_now()
                )
            if self.storage_profile == QUERY_STORAGE_PROFILE_V2:
                receipt_basis.update(
                    {
                        "storage_profile": QUERY_STORAGE_PROFILE_V2,
                        "storage_profile_sha256": _storage_profile_sha256(
                            sqlite_runtime
                        ),
                        "invariant_policy": _compact_invariant_policy(),
                        "sqlite_runtime": sqlite_runtime,
                    }
                )
            if self.build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
                strategy_policy = _low_peak_build_strategy_policy(
                    self.storage_profile, sqlite_runtime
                )
                receipt_basis.update(
                    {
                        "storage_profile": self.storage_profile,
                        "sqlite_runtime": sqlite_runtime,
                        "build_strategy": strategy_policy,
                        "build_strategy_sha256": _digest_json(
                            strategy_policy
                        ),
                    }
                )
            receipt = {
                **receipt_basis,
                "receipt_sha256": _digest_json(receipt_basis),
            }
            receipt = _validate_query_receipt(receipt)
            if prior_receipt is not None and prior_receipt != receipt:
                raise CorpusQueryError("query_receipt_conflict", "persisted query receipt conflicts")
            _write_json(stage / "receipt.json", receipt, exclusive=True)
            _fsync_file(database)
            _fsync_directory(stage)
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.replace(str(stage), str(final))
            published = True
            _fsync_directory(final.parent)
            _ensure_external_receipt(receipt_path, receipt)
            release_staging_lock()
            return receipt
        except BaseException:
            try:
                if not published and os.path.lexists(str(stage)):
                    _remove_validated_query_stage(stage)
            finally:
                release_staging_lock()
            raise


class LegacySnapshotIndex:
    """Read-only verified legacy query index."""

    def __init__(self, directory: Union[str, Path]) -> None:
        self.root = Path(directory).expanduser().absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            raise CorpusQueryError("index_unsafe", "query index root is unsafe")
        _validate_index_directory_layout(self.root)
        self.receipt = _validate_query_receipt(_read_json(self.root / "receipt.json"))
        receipt_schema = self.receipt.get("schema")
        database = self.root / "index.sqlite3"
        observed_bytes, observed_digest = _file_hash(database)
        if (
            observed_bytes != self.receipt.get("database_bytes")
            or observed_digest != self.receipt.get("database_sha256")
        ):
            raise CorpusQueryError("query_database_invalid", "query database digest does not verify")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA query_only=ON")
        user_version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        expected_user_version = (
            QUERY_USER_VERSION_V1
            if receipt_schema
            in {QUERY_RECEIPT_SCHEMA_V1, QUERY_RECEIPT_SCHEMA_V3}
            else QUERY_USER_VERSION_V2
        )
        storage_profile = (
            QUERY_STORAGE_PROFILE_V1
            if user_version == QUERY_USER_VERSION_V1
            else QUERY_STORAGE_PROFILE_V2
        )
        expected_schema = _expected_schema_fingerprint(storage_profile)
        observed_runtime = _sqlite_runtime(self.connection)
        if (
            int(self.connection.execute("PRAGMA application_id").fetchone()[0])
            != QUERY_APPLICATION_ID
            or user_version != expected_user_version
            or self.receipt.get("sqlite_application_id") != QUERY_APPLICATION_ID
            or self.receipt.get("sqlite_user_version") != expected_user_version
            or self.receipt.get("schema_fingerprint") != expected_schema
            or _schema_fingerprint(self.connection) != expected_schema
            or (
                receipt_schema
                in {
                    QUERY_RECEIPT_SCHEMA_V2,
                    QUERY_RECEIPT_SCHEMA_V3,
                    QUERY_RECEIPT_SCHEMA_V4,
                }
                and self.receipt.get("sqlite_runtime") != observed_runtime
            )
        ):
            self.close()
            raise CorpusQueryError("query_schema_invalid", "query index schema does not verify")
        self.user_version = user_version
        self.storage_profile = storage_profile
        self.build_strategy = (
            QUERY_BUILD_STRATEGY_LOW_PEAK
            if receipt_schema in {QUERY_RECEIPT_SCHEMA_V3, QUERY_RECEIPT_SCHEMA_V4}
            else QUERY_BUILD_STRATEGY_LEGACY_VACUUM
        )
        self.invariant_policy = _compact_invariant_policy()
        metadata = {
            str(row[0]): str(row[1])
            for row in self.connection.execute(
                "SELECT key,value FROM metadata ORDER BY key"
            )
        }
        expected_metadata = {
            "schema": (
                QUERY_INDEX_SCHEMA_V1
                if user_version == QUERY_USER_VERSION_V1
                else QUERY_INDEX_SCHEMA_V2
            ),
            "snapshot_id": str(self.receipt.get("snapshot_id")),
            "stable_content_sha256": str(self.receipt.get("stable_content_sha256")),
            "index_content_sha256": str(self.receipt.get("index_content_sha256")),
        }
        if user_version == QUERY_USER_VERSION_V2:
            expected_metadata.update(
                {
                    "canonical_schema_fingerprint": expected_schema,
                    "coverage_sha256": str(self.receipt["coverage_sha256"]),
                    "coverage_truth": COVERAGE_TRUTH,
                    "fixtures_sha256": str(self.receipt["fixtures_sha256"]),
                    "invariant_policy": canonical_json(self.invariant_policy),
                    "languages": canonical_json(self.receipt["languages"]),
                    "sqlite_runtime": canonical_json(observed_runtime),
                    "storage_profile_sha256": _storage_profile_sha256(observed_runtime),
                    "topology_summary": canonical_json(
                        self.receipt["topology_summary"]
                    ),
                }
            )
        if metadata != expected_metadata:
            self.close()
            raise CorpusQueryError(
                "query_metadata_invalid", "query metadata does not match its closed receipt"
            )
        digest, count = _index_content_digest(
            self.connection,
            user_version,
            self.invariant_policy if user_version == QUERY_USER_VERSION_V2 else None,
        )
        if digest != self.receipt.get("index_content_sha256") or count != self.receipt.get("row_count"):
            self.close()
            raise CorpusQueryError("query_content_invalid", "query index content does not verify")
        self.snapshot_id = str(self.receipt["snapshot_id"])
        self.kind = "legacy_slice"

    def close(self) -> None:
        self.connection.close()

    def identity_rows(self) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
        status_columns = (
            ",namespace_status,semantic_status"
            if self.user_version == QUERY_USER_VERSION_V1
            else ""
        )
        for row in self.connection.execute(
            """
            SELECT row_id,source_path,source_revision,line_number,
                   source_language,target_language,source_bytes,target_bytes,
                   classification,semantic_eligibility,row_kind%s
            FROM entries
            ORDER BY hex(CAST(source_path AS BLOB)),line_number,
                     source_language,COALESCE(target_language,''),row_id
            """ % status_columns
        ):
            namespace_status = (
                row["namespace_status"]
                if self.user_version == QUERY_USER_VERSION_V1
                else self.invariant_policy["namespace_status"]
            )
            semantic_status = (
                row["semantic_status"]
                if self.user_version == QUERY_USER_VERSION_V1
                else self.invariant_policy["semantic_status_by_row_kind"][
                    row["row_kind"]
                ]
            )
            content = {
                "evidence_row_id": row["row_id"],
                "source_path": row["source_path"],
                "source_revision": row["source_revision"],
                "line_number": int(row["line_number"]),
                "source_language": row["source_language"],
                "target_language": row["target_language"],
                "source_hex": bytes(row["source_bytes"]).hex(),
                "target_hex": (
                    None
                    if row["target_bytes"] is None
                    else bytes(row["target_bytes"]).hex()
                ),
                "classification": row["classification"],
                "semantic_eligibility": row["semantic_eligibility"],
                "namespace_status": namespace_status,
                "semantic_status": semantic_status,
            }
            identity = "legacy-line:%s:%020d:%s:%s" % (
                str(row["source_path"]).encode("utf-8").hex(),
                int(row["line_number"]),
                row["source_language"],
                row["target_language"] or "-",
            )
            comparison_content = {
                key: content[key]
                for key in (
                    "source_path",
                    "line_number",
                    "source_language",
                    "target_language",
                    "source_hex",
                    "target_hex",
                    "classification",
                    "semantic_eligibility",
                    "namespace_status",
                    "semantic_status",
                )
            }
            yield identity, _digest_json(comparison_content), content

    def coverage(self) -> Dict[str, Any]:
        pairs = {
            "%s>%s" % (row[0], row[1]): int(row[2])
            for row in self.connection.execute(
                """
                SELECT source_language,target_language,COUNT(*) FROM entries
                WHERE row_kind='pair' GROUP BY source_language,target_language
                ORDER BY source_language,target_language
                """
            )
        }
        languages = {
            str(row[0]): int(row[1])
            for row in self.connection.execute(
                "SELECT source_language,COUNT(*) FROM entries GROUP BY source_language ORDER BY source_language"
            )
        }
        return {
            "snapshot_id": self.snapshot_id,
            "snapshot_kind": self.kind,
            "languages": languages,
            "directions": pairs,
            "coverage_sha256": self.receipt["coverage_sha256"],
            "coverage_truth": COVERAGE_TRUTH,
        }


def _current_semantic_header(receipt: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "decision_id": receipt.get("decision_id"),
        "snapshot_date": receipt.get("snapshot_date"),
        "synthetic_fixture": receipt.get("synthetic_fixture"),
        "artifact_manifest_digest": receipt.get("artifact_manifest_digest"),
        "dumpstatus_manifest_digest": receipt.get("dumpstatus_manifest_digest"),
        "relation": receipt.get("relation"),
        "qid_role": receipt.get("qid_role"),
        "missing_relation": receipt.get("missing_relation"),
        "forbidden_inferences": receipt.get("forbidden_inferences"),
    }


class CurrentSnapshotIndex:
    """Deep read-only adapter for one staged current-refresh snapshot."""

    def __init__(self, directory: Union[str, Path]) -> None:
        try:
            from .wikidict_current_refresh import (
                SNAPSHOT_RECEIPT_SCHEMA,
                SQLITE_APPLICATION_ID,
                SQLITE_USER_VERSION,
                _file_sha256,
                _receipt_digest as current_receipt_digest,
                _schema_fingerprint as current_schema_fingerprint,
                _semantic_digest,
            )
        except ImportError as exc:
            raise CorpusQueryError("current_provider_unavailable", "current provider is unavailable") from exc
        self.root = Path(directory).expanduser().absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            raise CorpusQueryError("current_snapshot_unsafe", "current snapshot root is unsafe")
        self.receipt = _read_json(self.root / "receipt.json")
        if (
            self.receipt.get("schema") != SNAPSHOT_RECEIPT_SCHEMA
            or self.receipt.get("receipt_digest") != current_receipt_digest(self.receipt)
            or self.receipt.get("queryable") is not True
            or self.receipt.get("truth_state") != "current_staged"
            or self.receipt.get("activation_performed") is not False
            or self.receipt.get("production_current_coverage_claimed") is not False
        ):
            raise CorpusQueryError("current_receipt_invalid", "current snapshot receipt does not verify")
        semantic = self.receipt.get("semantic_digest")
        if not isinstance(semantic, str) or _DIGEST_RE.fullmatch(semantic) is None or self.root.name != semantic:
            raise CorpusQueryError("current_identity_invalid", "current snapshot path is not its content address")
        database = self.root / "graph.sqlite3"
        observed_bytes, observed_digest = _file_sha256(database)
        if observed_bytes != self.receipt.get("database_bytes") or observed_digest != self.receipt.get("database_sha256"):
            raise CorpusQueryError("current_database_invalid", "current database digest does not verify")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA query_only=ON")
        if (
            int(self.connection.execute("PRAGMA application_id").fetchone()[0])
            != SQLITE_APPLICATION_ID
            or int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            != SQLITE_USER_VERSION
            or current_schema_fingerprint(self.connection) != self.receipt.get("schema_fingerprint")
        ):
            self.close()
            raise CorpusQueryError("current_schema_invalid", "current schema does not verify")
        computed = _semantic_digest(self.connection, _current_semantic_header(self.receipt))
        if computed != semantic:
            self.close()
            raise CorpusQueryError("current_semantic_invalid", "current semantic content address does not verify")
        counts = {
            "canonical_pages": int(self.connection.execute("SELECT COUNT(*) FROM canonical_pages").fetchone()[0]),
            "wikipedia_redirect_aliases": int(self.connection.execute("SELECT COUNT(*) FROM redirect_aliases").fetchone()[0]),
            "directed_topic_edges": int(self.connection.execute("SELECT COUNT(*) FROM topic_edges").fetchone()[0]),
            "quarantine_rows": int(self.connection.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]),
        }
        pairs = {
            "%s>%s" % (row[0], row[1]): int(row[2])
            for row in self.connection.execute(
                "SELECT source_language,target_language,COUNT(*) FROM topic_edges "
                "GROUP BY source_language,target_language ORDER BY source_language,target_language"
            )
        }
        if counts != self.receipt.get("counts") or pairs != self.receipt.get("directed_pair_counts"):
            self.close()
            raise CorpusQueryError("current_counts_invalid", "current count claims do not verify")
        self.snapshot_id = str(self.receipt["snapshot_id"])
        self.kind = "current_staged"

    def close(self) -> None:
        self.connection.close()

    def identity_rows(self) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
        for row in self.connection.execute(
            "SELECT qid,source_language,target_language,source_title,target_title,relation "
            "FROM topic_edges ORDER BY qid,source_language,target_language"
        ):
            identity = "%s|%s|%s" % (row[0], row[1], row[2])
            content = {
                "qid": row[0],
                "source_language": row[1],
                "target_language": row[2],
                "source_hex": bytes(row[3]).hex(),
                "target_hex": bytes(row[4]).hex(),
                "relation": row[5],
            }
            yield identity, _digest_json(content), content

    def coverage(self) -> Dict[str, Any]:
        languages = {
            str(row[0]): {
                key: int(row[index])
                for index, key in enumerate(
                    (
                        "raw_page_rows",
                        "unique_page_count",
                        "namespace_zero_pages",
                        "pages_without_qid",
                        "excluded_non_main_pages",
                        "canonical_pages",
                        "redirect_aliases",
                        "quarantined_rows",
                    ),
                    start=1,
                )
            }
            for row in self.connection.execute("SELECT * FROM coverage ORDER BY language")
        }
        return {
            "snapshot_id": self.snapshot_id,
            "snapshot_kind": self.kind,
            "languages": languages,
            "directions": dict(self.receipt["directed_pair_counts"]),
            "coverage_truth": "missing_qid_or_edge_is_coverage_unknown",
        }


def current_snapshot_debt(
    capacity_receipt: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    capacity = dict(capacity_receipt or {})
    capacity_live = bool(capacity) and capacity_receipt_is_live(capacity)
    capacity_blocked = capacity_live and capacity.get("ok") is not True
    capacity_observation_expired = bool(capacity) and not capacity_live
    basis = {
        "schema": CURRENT_DEBT_SCHEMA,
        "status": "capacity_blocked" if capacity_blocked else "missing_current_snapshot",
        "code": (
            "current_capacity_gate_failed"
            if capacity_blocked
            else (
                "current_capacity_observation_expired"
                if capacity_observation_expired
                else "current_snapshot_not_built"
            )
        ),
        "queryable": False,
        "production_current_fabricated": False,
        "capacity_receipt": capacity if capacity else None,
        "capacity_receipt_live": capacity_live,
        "capacity_observation_expired": capacity_observation_expired,
        "next_action": (
            "free capacity and rerun the locked preflight"
            if capacity_blocked
            else (
                "rerun the live capacity preflight before production work"
                if capacity_observation_expired
                else "supply one verified staged-current snapshot receipt"
            )
        ),
    }
    return {**basis, "debt_sha256": _digest_json(basis)}


def persist_current_snapshot_debt(
    state_root: Union[str, Path],
    capacity_receipt: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Persist typed missing/capacity debt without creating a current claim."""

    requested = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
    if requested.is_symlink() or not requested.is_dir():
        raise CorpusQueryError("state_unsafe", "current-debt state root must be a real directory")
    root = Path(os.path.realpath(str(requested)))
    receipt = current_snapshot_debt(capacity_receipt)
    path = root / "receipts" / "current" / (
        "current-snapshot-debt-" + receipt["debt_sha256"] + ".json"
    )
    if path.exists():
        if _read_json(path) != receipt:
            raise CorpusQueryError("current_debt_conflict", "persisted current debt conflicts")
    else:
        _write_json(path, receipt, exclusive=True)
    return {**receipt, "receipt_path": str(path)}


def _encode_cursor(value: Mapping[str, Any]) -> str:
    basis = dict(value)
    envelope = {"basis": basis, "sha256": _digest_json(basis)}
    raw = canonical_json(envelope).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(value: Optional[str], query_sha256: str) -> Optional[List[Any]]:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 8192:
        raise CorpusQueryError("cursor_invalid", "query cursor is invalid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        envelope = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise CorpusQueryError("cursor_invalid", "query cursor is malformed") from exc
    if (
        not isinstance(envelope, Mapping)
        or set(envelope) != {"basis", "sha256"}
        or not isinstance(envelope.get("basis"), Mapping)
        or set(envelope["basis"]) != {"query_sha256", "after"}
        or envelope.get("sha256") != _digest_json(envelope["basis"])
        or envelope["basis"].get("query_sha256") != query_sha256
        or not isinstance(envelope["basis"].get("after"), list)
    ):
        raise CorpusQueryError("cursor_invalid", "query cursor does not bind this query")
    return list(envelope["basis"]["after"])


def _cursor_query_sha(snapshot_id: str, query: Mapping[str, Any]) -> str:
    """Bind an opaque cursor to both the query semantics and provider cut."""

    return _digest_json(
        {
            "snapshot_id": snapshot_id,
            "query": {
                key: value for key, value in query.items() if key != "limit"
            },
        }
    )


def _prefix_upper(prefix: bytes) -> Optional[bytes]:
    value = bytearray(prefix)
    for index in range(len(value) - 1, -1, -1):
        if value[index] != 0xFF:
            value[index] += 1
            return bytes(value[: index + 1])
    return None


def _result_envelope(
    provider: Any,
    query: Mapping[str, Any],
    items: List[Dict[str, Any]],
    next_cursor: Optional[str],
) -> Dict[str, Any]:
    basis = {
        "schema": QUERY_RESULT_SCHEMA,
        "snapshot_id": provider.snapshot_id,
        "snapshot_kind": provider.kind,
        "query": dict(query),
        "items": items,
        "next_cursor": next_cursor,
        "count": len(items),
        "bounded": True,
        "network_required": False,
        "truth_boundary": (
            TRUTH_BOUNDARY
            if provider.kind == "legacy_slice"
            else "external_topic_identity_not_lexical_sense"
        ),
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }
    return {**basis, "result_sha256": _digest_json(basis)}


def _legacy_item(row: sqlite3.Row, provider: LegacySnapshotIndex) -> Dict[str, Any]:
    source = bytes(row["source_bytes"])
    target = None if row["target_bytes"] is None else bytes(row["target_bytes"])
    if provider.user_version == QUERY_USER_VERSION_V1:
        namespace_status = row["namespace_status"]
        semantic_status = row["semantic_status"]
        evidence_source = row["evidence_source"]
        uncertainty = row["uncertainty"]
    else:
        policy = provider.invariant_policy
        namespace_status = policy["namespace_status"]
        semantic_status = policy["semantic_status_by_row_kind"][row["row_kind"]]
        evidence_source = policy["evidence_source"]
        uncertainty = policy["uncertainty"][0]
    return {
        "identity": row["row_id"],
        "language": row["source_language"],
        "script": "not_inferred",
        "original_string": source.decode("utf-8", "strict"),
        "original_utf8_hex": source.hex(),
        "snapshot_id": row["snapshot_id"],
        "direction": {
            "source_language": row["source_language"],
            "target_language": row["target_language"],
        },
        "target_original_string": None if target is None else target.decode("utf-8", "strict"),
        "target_utf8_hex": None if target is None else target.hex(),
        "evidence_source": {
            "kind": evidence_source,
            "file_id": row["file_id"],
            "line_number": int(row["line_number"]),
        },
        "eligibility": {
            "semantic_eligibility": row["semantic_eligibility"],
            "namespace_status": namespace_status,
            "discovery_eligible": False,
        },
        "uncertainty": [uncertainty],
        "classification": row["classification"],
        "semantic_status": semantic_status,
    }


def _current_item(row: sqlite3.Row, snapshot_id: str) -> Dict[str, Any]:
    source = bytes(row["source_title"])
    target = bytes(row["target_title"])
    return {
        "identity": "%s|%s|%s" % (row["qid"], row["source_language"], row["target_language"]),
        "qid": row["qid"],
        "language": row["source_language"],
        "script": "not_inferred",
        "original_string": source.decode("utf-8", "strict"),
        "original_utf8_hex": source.hex(),
        "snapshot_id": snapshot_id,
        "direction": {
            "source_language": row["source_language"],
            "target_language": row["target_language"],
        },
        "target_original_string": target.decode("utf-8", "strict"),
        "target_utf8_hex": target.hex(),
        "evidence_source": {"kind": row["relation"], "qid": row["qid"]},
        "eligibility": {
            "semantic_eligibility": "topic_alignment_only",
            "namespace_status": "numeric_namespace_zero_verified",
            "discovery_eligible": False,
        },
        "uncertainty": ["external_topic_identity_is_not_lexical_sense"],
        "classification": "source_observation",
        "semantic_status": row["relation"],
    }


class CorpusQueryCore:
    """Bounded exact/prefix/pair/neighborhood/reciprocal/cycle facade."""

    def __init__(
        self,
        legacy_index: Union[str, Path, LegacySnapshotIndex],
        *,
        current_snapshot: Optional[Union[str, Path, CurrentSnapshotIndex]] = None,
        current_capacity_receipt: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.legacy = (
            legacy_index
            if isinstance(legacy_index, LegacySnapshotIndex)
            else LegacySnapshotIndex(legacy_index)
        )
        self.current = (
            current_snapshot
            if isinstance(current_snapshot, CurrentSnapshotIndex)
            else CurrentSnapshotIndex(current_snapshot)
            if current_snapshot is not None
            else None
        )
        self.current_debt = None if self.current is not None else current_snapshot_debt(
            current_capacity_receipt
        )
        self.providers = {self.legacy.snapshot_id: self.legacy}
        if self.current is not None:
            self.providers[self.current.snapshot_id] = self.current

    def close(self) -> None:
        closed = set()
        for provider in self.providers.values():
            if id(provider) not in closed:
                provider.close()
                closed.add(id(provider))

    def provider(self, snapshot_id: str) -> Any:
        if snapshot_id not in self.providers:
            raise CorpusQueryError("snapshot_unavailable", "requested snapshot is not registered")
        return self.providers[snapshot_id]

    def scan(
        self,
        snapshot_id: str,
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Traverse one provider through the same hard response bound as queries.

        This is an audit/rebuild primitive, not an unbounded export.  A caller
        that needs every row must replay the opaque, query-bound cursor until
        ``next_cursor`` is null.  The item envelope retains the provider's
        evidence and non-equivalence boundary.
        """

        provider = self.provider(snapshot_id)
        limit = _limit(limit)
        query = {"kind": "scan", "limit": limit}
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if provider.kind == "legacy_slice":
            if after is not None and len(after) != 1:
                raise CorpusQueryError("cursor_invalid", "scan cursor shape is invalid")
            after_id = "" if after is None else _text(after[0], "cursor.after")
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM entries WHERE row_id>? "
                    "ORDER BY row_id LIMIT ?",
                    (after_id, limit + 1),
                )
            )
            items = [_legacy_item(row, provider) for row in rows[:limit]]
            last = [rows[limit - 1]["row_id"]] if len(rows) > limit else None
        else:
            if after is not None and len(after) != 3:
                raise CorpusQueryError("cursor_invalid", "scan cursor shape is invalid")
            after_qid = "" if after is None else _text(after[0], "cursor.qid")
            after_source = (
                "" if after is None else _language(after[1], "cursor.source_language")
            )
            after_target = (
                "" if after is None else _language(after[2], "cursor.target_language")
            )
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM topic_edges "
                    "WHERE (qid>? OR (qid=? AND (source_language>? OR "
                    "(source_language=? AND target_language>?)))) "
                    "ORDER BY qid,source_language,target_language LIMIT ?",
                    (
                        after_qid,
                        after_qid,
                        after_source,
                        after_source,
                        after_target,
                        limit + 1,
                    ),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                [
                    rows[limit - 1]["qid"],
                    rows[limit - 1]["source_language"],
                    rows[limit - 1]["target_language"],
                ]
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": last}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def status(self) -> Dict[str, Any]:
        basis = {
            "schema": "hapa.language.wikidict-query-status.v1",
            "snapshots": [
                {"snapshot_id": item.snapshot_id, "snapshot_kind": item.kind, "queryable": True}
                for item in sorted(self.providers.values(), key=lambda row: row.snapshot_id)
            ],
            "current": (
                {"snapshot_id": self.current.snapshot_id, "status": "current_staged", "queryable": True}
                if self.current is not None
                else self.current_debt
            ),
            "max_query_limit": MAX_QUERY_LIMIT,
            "network_required": False,
        }
        return {**basis, "status_sha256": _digest_json(basis)}

    def exact_title(
        self,
        snapshot_id: str,
        language: str,
        title: Union[str, bytes],
        *,
        target_language: Optional[str] = None,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        target = None if target_language is None else _language(target_language, "target_language")
        raw = _bytes(title, "title")
        limit = _limit(limit)
        query = {
            "kind": "exact_title",
            "language": language,
            "target_language": target,
            "title_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 1:
            raise CorpusQueryError("cursor_invalid", "exact cursor shape is invalid")
        after_id = "" if after is None else _text(after[0], "cursor.after")
        if provider.kind == "legacy_slice":
            parameters: List[Any] = [snapshot_id, language]
            statement = (
                "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
            )
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += "AND source_sha256=? AND source_bytes=? AND row_id>? ORDER BY row_id LIMIT ?"
            parameters.extend((hashlib.sha256(raw).hexdigest(), raw, after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_legacy_item(row, provider) for row in rows[:limit]]
            last = rows[limit - 1]["row_id"] if len(rows) > limit else None
        else:
            parameters = [language, raw]
            statement = (
                "SELECT * FROM topic_edges WHERE source_language=? AND source_title=? "
            )
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += "AND (qid || '|' || source_language || '|' || target_language)>? "
            statement += "ORDER BY qid,source_language,target_language LIMIT ?"
            parameters.extend((after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                "%s|%s|%s" % (rows[limit - 1]["qid"], rows[limit - 1]["source_language"], rows[limit - 1]["target_language"])
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": [last]}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def prefix_title(
        self,
        snapshot_id: str,
        language: str,
        prefix: Union[str, bytes],
        *,
        target_language: Optional[str] = None,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        target = None if target_language is None else _language(target_language, "target_language")
        raw = _bytes(prefix, "prefix")
        upper = _prefix_upper(raw)
        if upper is None:
            raise CorpusQueryError("prefix_unbounded", "all-FF prefix has no bounded upper range")
        limit = _limit(limit)
        query = {
            "kind": "prefix_title",
            "language": language,
            "target_language": target,
            "prefix_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 2:
            raise CorpusQueryError("cursor_invalid", "prefix cursor shape is invalid")
        after_source = b"" if after is None else bytes.fromhex(_text(after[0], "cursor.source"))
        after_id = "" if after is None else _text(after[1], "cursor.id")
        if provider.kind == "legacy_slice":
            parameters: List[Any] = [snapshot_id, language]
            statement = "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
            if target is not None:
                statement += "AND target_language=? "
                parameters.append(target)
            statement += (
                "AND source_bytes>=? AND source_bytes<? "
                "AND (source_bytes>? OR (source_bytes=? AND row_id>?)) "
                "ORDER BY source_bytes,row_id LIMIT ?"
            )
            parameters.extend((raw, upper, after_source, after_source, after_id, limit + 1))
            rows = list(provider.connection.execute(statement, tuple(parameters)))
            items = [_legacy_item(row, provider) for row in rows[:limit]]
            last = (
                [bytes(rows[limit - 1]["source_bytes"]).hex(), rows[limit - 1]["row_id"]]
                if len(rows) > limit
                else None
            )
        else:
            parameters = [language]
            target_clause = ""
            if target is not None:
                target_clause = "AND target_language=? "
                parameters.append(target)
            parameters.extend((raw, upper, after_source, after_source, after_id, limit + 1))
            rows = list(
                provider.connection.execute(
                    """
                    SELECT * FROM topic_edges
                    WHERE source_language=? %s AND source_title>=? AND source_title<?
                      AND (source_title>? OR (
                        source_title=? AND (qid || '|' || source_language || '|' || target_language)>?
                      ))
                    ORDER BY source_title,qid,source_language,target_language LIMIT ?
                    """ % target_clause,
                    tuple(parameters),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                [
                    bytes(rows[limit - 1]["source_title"]).hex(),
                    "%s|%s|%s" % (rows[limit - 1]["qid"], rows[limit - 1]["source_language"], rows[limit - 1]["target_language"]),
                ]
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": last}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def pair(
        self,
        snapshot_id: str,
        source_language: str,
        target_language: str,
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        source = _language(source_language, "source_language")
        target = _language(target_language, "target_language")
        if source == target:
            raise CorpusQueryError("direction_invalid", "pair query requires different languages")
        limit = _limit(limit)
        query = {"kind": "pair", "source_language": source, "target_language": target, "limit": limit}
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 1:
            raise CorpusQueryError("cursor_invalid", "pair cursor shape is invalid")
        after_id = "" if after is None else _text(after[0], "cursor.after")
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
                    "AND target_language=? AND row_id>? ORDER BY row_id LIMIT ?",
                    (snapshot_id, source, target, after_id, limit + 1),
                )
            )
            items = [_legacy_item(row, provider) for row in rows[:limit]]
            last = rows[limit - 1]["row_id"] if len(rows) > limit else None
        else:
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM topic_edges WHERE source_language=? AND target_language=? "
                    "AND (qid || '|' || source_language || '|' || target_language)>? "
                    "ORDER BY qid,source_language,target_language LIMIT ?",
                    (source, target, after_id, limit + 1),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                "%s|%s|%s" % (rows[limit - 1]["qid"], source, target)
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": [last]}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def neighborhood(
        self,
        snapshot_id: str,
        language: str,
        title: Union[str, bytes],
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        language = _language(language)
        raw = _bytes(title, "title")
        limit = _limit(limit)
        query = {"kind": "neighborhood", "language": language, "title_utf8_hex": raw.hex(), "limit": limit}
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 2:
            raise CorpusQueryError(
                "cursor_invalid", "neighborhood cursor shape is invalid"
            )
        after_target = "" if after is None else _language(after[0], "cursor.target_language")
        after_id = "" if after is None else _text(after[1], "cursor.id")
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM entries WHERE snapshot_id=? AND source_language=? "
                    "AND source_sha256=? AND source_bytes=? AND target_language IS NOT NULL "
                    "AND (target_language>? OR (target_language=? AND row_id>?)) "
                    "ORDER BY target_language,row_id LIMIT ?",
                    (
                        snapshot_id,
                        language,
                        hashlib.sha256(raw).hexdigest(),
                        raw,
                        after_target,
                        after_target,
                        after_id,
                        limit + 1,
                    ),
                )
            )
            items = [_legacy_item(row, provider) for row in rows[:limit]]
            last = (
                [rows[limit - 1]["target_language"], rows[limit - 1]["row_id"]]
                if len(rows) > limit
                else None
            )
        else:
            rows = list(
                provider.connection.execute(
                    "SELECT * FROM topic_edges WHERE source_language=? AND source_title=? "
                    "AND (target_language>? OR (target_language=? AND qid>?)) "
                    "ORDER BY target_language,qid LIMIT ?",
                    (language, raw, after_target, after_target, after_id, limit + 1),
                )
            )
            items = [_current_item(row, provider.snapshot_id) for row in rows[:limit]]
            last = (
                [rows[limit - 1]["target_language"], rows[limit - 1]["qid"]]
                if len(rows) > limit
                else None
            )
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": last}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def reciprocal(
        self,
        snapshot_id: str,
        source_language: str,
        target_language: str,
        source_title: Union[str, bytes],
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        source = _language(source_language, "source_language")
        target = _language(target_language, "target_language")
        raw = _bytes(source_title, "source_title")
        limit = _limit(limit)
        query = {
            "kind": "reciprocal",
            "source_language": source,
            "target_language": target,
            "source_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 2:
            raise CorpusQueryError("cursor_invalid", "reciprocal cursor shape is invalid")
        after_forward = "" if after is None else _text(after[0], "cursor.forward")
        after_reverse = "" if after is None else _text(after[1], "cursor.reverse")
        if provider.kind == "legacy_slice":
            rows = list(
                provider.connection.execute(
                    """
                    SELECT f.row_id AS forward_id,r.row_id AS reverse_id,
                           f.source_bytes AS source_bytes,f.target_bytes AS target_bytes,
                           f.classification AS forward_classification,
                           r.classification AS reverse_classification
                    FROM entries f JOIN entries r
                      ON r.snapshot_id=f.snapshot_id
                     AND r.source_language=f.target_language
                     AND r.target_language=f.source_language
                     AND r.source_bytes=f.target_bytes
                     AND r.target_bytes=f.source_bytes
                    WHERE f.snapshot_id=? AND f.source_language=? AND f.target_language=?
                      AND f.source_sha256=? AND f.source_bytes=?
                      AND (f.row_id>? OR (f.row_id=? AND r.row_id>?))
                    ORDER BY f.row_id,r.row_id LIMIT ?
                    """,
                    (
                        snapshot_id,
                        source,
                        target,
                        hashlib.sha256(raw).hexdigest(),
                        raw,
                        after_forward,
                        after_forward,
                        after_reverse,
                        limit + 1,
                    ),
                )
            )
            items = [
                {
                    "forward_identity": row[0],
                    "reverse_identity": row[1],
                    "source_utf8_hex": bytes(row[2]).hex(),
                    "target_utf8_hex": bytes(row[3]).hex(),
                    "forward_classification": row[4],
                    "reverse_classification": row[5],
                    "reciprocal_evidence_only": True,
                }
                for row in rows[:limit]
            ]
            last = (
                [rows[limit - 1][0], rows[limit - 1][1]]
                if len(rows) > limit
                else None
            )
        else:
            rows = list(
                provider.connection.execute(
                    """
                    SELECT f.* FROM topic_edges f JOIN topic_edges r
                      ON r.qid=f.qid AND r.source_language=f.target_language
                     AND r.target_language=f.source_language
                    WHERE f.source_language=? AND f.target_language=? AND f.source_title=?
                      AND f.qid>?
                    ORDER BY f.qid LIMIT ?
                    """,
                    (source, target, raw, after_forward, limit + 1),
                )
            )
            items = [
                {**_current_item(row, provider.snapshot_id), "reciprocal_evidence_only": True}
                for row in rows[:limit]
            ]
            last = [rows[limit - 1]["qid"], "current"] if len(rows) > limit else None
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": last}
        )
        return _result_envelope(provider, query, items, next_cursor)

    def cycle(
        self,
        snapshot_id: str,
        languages: Sequence[str],
        seed: Union[str, bytes],
        *,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        selected = [_language(value, "languages") for value in languages]
        if (
            not 2 <= len(selected) <= MAX_CYCLE_LANGUAGES
            or len(set(selected)) != len(selected)
        ):
            raise CorpusQueryError("cycle_invalid", "cycle languages must be unique and bounded")
        raw = _bytes(seed, "seed")
        limit = _limit(limit)
        query = {
            "kind": "cycle",
            "languages": selected,
            "seed_utf8_hex": raw.hex(),
            "limit": limit,
        }
        query_sha = _cursor_query_sha(snapshot_id, query)
        after = _decode_cursor(cursor, query_sha)
        if after is not None and len(after) != 1:
            raise CorpusQueryError("cursor_invalid", "cycle cursor shape is invalid")
        after_id = "" if after is None else _text(after[0], "cursor.after")
        if provider.kind == "current_staged":
            language_placeholders = ",".join("?" for _ in selected)
            qids = [
                str(row[0])
                for row in provider.connection.execute(
                    "SELECT qid FROM canonical_pages "
                    "WHERE language=? AND title=? AND qid>? AND qid IN ("
                    "SELECT qid FROM canonical_pages WHERE language IN (%s) "
                    "GROUP BY qid HAVING COUNT(DISTINCT language)=?"
                    ") ORDER BY qid LIMIT ?" % language_placeholders,
                    (selected[0], raw, after_id, *selected, len(selected), limit + 1),
                )
            ]
            items = []
            for qid in qids[:limit]:
                pages = {
                    str(row[0]): bytes(row[1])
                    for row in provider.connection.execute(
                        "SELECT language,title FROM canonical_pages WHERE qid=? ORDER BY language",
                        (qid,),
                    )
                }
                items.append(
                    {
                        "qid": qid,
                        "languages": selected,
                        "titles_utf8_hex": [pages[language].hex() for language in selected],
                        "cycle_evidence_only": True,
                    }
                )
            last = qids[limit - 1] if len(qids) > limit else None
        else:
            if after_id:
                items = []
                last = None
                return _result_envelope(provider, query, items, None)
            current = raw
            edges = []
            closed = True
            route = selected + [selected[0]]
            for source, target in zip(route, route[1:]):
                row = provider.connection.execute(
                    "SELECT row_id,source_bytes,target_bytes FROM entries WHERE snapshot_id=? "
                    "AND source_language=? AND target_language=? AND source_bytes=? "
                    "ORDER BY row_id LIMIT 1",
                    (snapshot_id, source, target, current),
                ).fetchone()
                if row is None:
                    closed = False
                    break
                current = bytes(row[2])
                edges.append({"identity": row[0], "source_utf8_hex": bytes(row[1]).hex(), "target_utf8_hex": current.hex()})
            items = (
                [{"languages": selected, "edges": edges, "cycle_evidence_only": True}]
                if closed and current == raw
                else []
            )
            last = None
        next_cursor = None if last is None else _encode_cursor(
            {"query_sha256": query_sha, "after": [last]}
        )
        return _result_envelope(provider, query, items[:limit], next_cursor)

    def coverage(self, snapshot_id: str) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        coverage = provider.coverage()
        basis = {
            "schema": QUERY_RESULT_SCHEMA,
            "snapshot_id": snapshot_id,
            "snapshot_kind": provider.kind,
            "query": {"kind": "coverage"},
            "coverage": coverage,
            "bounded": True,
            "network_required": False,
            "lexical_absence_claimed": False,
        }
        return {**basis, "result_sha256": _digest_json(basis)}

    def health(self, snapshot_id: str) -> Dict[str, Any]:
        provider = self.provider(snapshot_id)
        integrity = provider.connection.execute("PRAGMA integrity_check").fetchone()[0]
        basis = {
            "schema": QUERY_RESULT_SCHEMA,
            "snapshot_id": snapshot_id,
            "snapshot_kind": provider.kind,
            "query": {"kind": "health"},
            "ok": integrity == "ok",
            "sqlite_integrity": integrity,
            "row_count": (
                provider.receipt["row_count"]
                if provider.kind == "legacy_slice"
                else provider.receipt["counts"]["directed_topic_edges"]
            ),
            "bounded": True,
            "network_required": False,
        }
        return {**basis, "result_sha256": _digest_json(basis)}

    def query_plan_audit(self) -> Dict[str, Any]:
        plans = {}
        for name, statement, parameters, expected in (
            (
                "legacy_scan",
                "SELECT row_id FROM entries WHERE row_id>? "
                "ORDER BY row_id LIMIT 10",
                ("",),
                "sqlite_autoindex_entries_1",
            ),
            (
                "legacy_exact",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? AND source_sha256=? AND source_bytes=? ORDER BY row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it", "0" * 64, b"x"),
                "entries_exact_idx",
            ),
            (
                "legacy_prefix",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? AND source_bytes>=? AND source_bytes<? ORDER BY source_bytes,row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it", b"a", b"b"),
                "entries_prefix_idx",
            ),
            (
                "legacy_pair",
                "SELECT row_id FROM entries WHERE snapshot_id=? AND source_language=? "
                "AND target_language=? ORDER BY row_id LIMIT 10",
                (self.legacy.snapshot_id, "en", "it"),
                "entries_direction_idx",
            ),
        ):
            details = [
                str(row[3])
                for row in self.legacy.connection.execute(
                    "EXPLAIN QUERY PLAN " + statement, parameters
                )
            ]
            plans[name] = {
                "ok": any(expected in detail for detail in details),
                "expected_index": expected,
                "details": details,
            }
        basis = {
            "schema": "hapa.language.wikidict-query-plan-audit.v1",
            "ok": all(value["ok"] for value in plans.values()),
            "plans": plans,
            "max_query_limit": MAX_QUERY_LIMIT,
        }
        return {**basis, "audit_sha256": _digest_json(basis)}


__all__ = [
    "CURRENT_DEBT_SCHEMA",
    "CorpusQueryCore",
    "CorpusQueryError",
    "CurrentSnapshotIndex",
    "LegacyQueryIndexBuilder",
    "LegacySnapshotIndex",
    "MAX_QUERY_LIMIT",
    "QUERY_BUILD_STRATEGY",
    "QUERY_BUILD_STRATEGY_LEGACY_VACUUM",
    "QUERY_BUILD_STRATEGY_LOW_PEAK",
    "QUERY_INDEX_SCHEMA",
    "QUERY_INDEX_SCHEMA_V1",
    "QUERY_INDEX_SCHEMA_V2",
    "QUERY_RECEIPT_SCHEMA",
    "QUERY_RECEIPT_SCHEMA_V1",
    "QUERY_RECEIPT_SCHEMA_V2",
    "QUERY_RECEIPT_SCHEMA_V3",
    "QUERY_RECEIPT_SCHEMA_V4",
    "QUERY_SCHEMA_FINGERPRINT_V2",
    "QUERY_STORAGE_PROFILE_V1",
    "QUERY_STORAGE_PROFILE_V2",
    "QUERY_USER_VERSION",
    "QUERY_USER_VERSION_V1",
    "QUERY_USER_VERSION_V2",
    "current_snapshot_debt",
    "legacy_query_index_directory",
    "legacy_query_receipt_path",
    "persist_current_snapshot_debt",
    "validate_slice_receipt",
]
