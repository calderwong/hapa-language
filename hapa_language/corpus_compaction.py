"""Offline, fail-closed staging for the operator-gated corpus v5 compaction.

This module never replaces the canonical corpus.  It makes a consistent
rollback snapshot, applies the operator-gated migration only to a staged copy,
builds a compact candidate with ``VACUUM INTO``, and returns a sealed receipt
plus an explicit activation plan for a later, quiesced operator window.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple, Union

from .corpus import (
    CORPUS_APPLICATION_ID,
    CORPUS_DATABASE_NAME,
    CORPUS_SCHEMA_VERSION,
    CorpusError,
    CorpusStore,
)
from .events import canonical_json, utc_now
from .wikidict_current_refresh import capacity_receipt_is_live


COMPACTION_RECEIPT_SCHEMA = "hapa.language.corpus-compaction-stage.v1"
ROLLBACK_NAME = "rollback-snapshot.sqlite3"
CANDIDATE_NAME = "compacted-candidate.sqlite3"
RECEIPT_NAME = "compaction-receipt.json"
MAX_SOURCE_BYTES = 128 * 1024 * 1024 * 1024
MAX_CONTENT_ROWS = 200_000_000
COPY_CHUNK_BYTES = 4 * 1024 * 1024
MAX_RECEIPT_BYTES = 1024 * 1024
HEX64 = frozenset("0123456789abcdef")
_SQLITE_HEADER = b"SQLite format 3\x00"


class CorpusCompactionError(RuntimeError):
    """A compaction stage could not be proven safe."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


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


def _online_backup(source: Path, destination: Path) -> None:
    _private_empty_file(destination)
    source_connection = _open_readonly(source)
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
        source_connection.close()
    os.chmod(str(destination), 0o600)
    _fsync_regular(destination)


def _immutable_snapshot(source: Path, destination: Path, maximum_bytes: int) -> None:
    def require_no_sidecars() -> None:
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                raise CorpusCompactionError(
                    "immutable_copy_unsafe",
                    "immutable copy requires a quiesced source with no SQLite sidecars",
                )

    require_no_sidecars()
    _copy_exact(source, destination, maximum_bytes)
    require_no_sidecars()
    _fsync_regular(destination)


def _capacity_gate(
    receipt: Mapping[str, Any],
    *,
    source_details: os.stat_result,
    staging_details: os.stat_result,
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
    estimated_peak = int(source_details.st_size) * 3
    required_start = estimated_peak + reserve
    if immediate < reserve or available < required_start:
        raise CorpusCompactionError(
            "capacity_blocked", "live receipt does not cover three staged files plus reserve"
        )
    return {
        "capacity_receipt_sha256": str(receipt["receipt_digest"]),
        "measured_at": str(receipt["measured_at"]),
        "expires_at": str(receipt["expires_at"]),
        "filesystem_device": device,
        "volume_total_bytes": int(receipt["volume_total_bytes"]),
        "immediately_free_bytes": immediate,
        "important_usage_available_bytes": important,
        "estimated_reclaimable_bytes": receipt.get("estimated_reclaimable_bytes"),
        "build_peak_bytes": int(receipt["build_peak_bytes"]),
        "untouched_reserve_bytes": reserve,
        "compaction_estimated_peak_bytes": estimated_peak,
        "compaction_required_start_bytes": required_start,
        "capacity_basis": (
            "important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        ),
        "live_and_same_volume": True,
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


def validate_compaction_receipt(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate a sealed compaction-stage receipt without trusting locators."""

    if not isinstance(value, Mapping):
        raise CorpusCompactionError("receipt_invalid", "compaction receipt must be an object")
    receipt = json.loads(canonical_json(dict(value)))
    if receipt.get("schema_version") != COMPACTION_RECEIPT_SCHEMA:
        raise CorpusCompactionError("receipt_invalid", "compaction receipt schema is invalid")
    if receipt.get("receipt_sha256") != _receipt_digest(receipt):
        raise CorpusCompactionError("receipt_invalid", "compaction receipt digest is invalid")
    started = _utc_datetime(receipt.get("started_at"), "started_at")
    completed = _utc_datetime(receipt.get("completed_at"), "completed_at")
    if completed < started:
        raise CorpusCompactionError("receipt_invalid", "receipt completed before it started")
    source = receipt.get("source")
    artifacts = receipt.get("artifacts")
    verification = receipt.get("verification")
    if not isinstance(source, dict) or source.get("bytes_and_identity_unchanged") is not True:
        raise CorpusCompactionError("receipt_invalid", "source immutability proof is absent")
    if source.get("path_disclosed") is not False or not _is_digest(source.get("sha256")):
        raise CorpusCompactionError("receipt_invalid", "source custody proof is invalid")
    if not isinstance(artifacts, dict) or set(artifacts) != {"rollback", "candidate"}:
        raise CorpusCompactionError("receipt_invalid", "artifact custody is invalid")
    for name, expected in (("rollback", ROLLBACK_NAME), ("candidate", CANDIDATE_NAME)):
        item = artifacts[name]
        if (
            not isinstance(item, dict)
            or item.get("filename") != expected
            or item.get("mode") != "0600"
            or item.get("single_link_regular_file") is not True
            or item.get("fsynced") is not True
            or not _is_digest(item.get("sha256"))
            or isinstance(item.get("logical_bytes"), bool)
            or not isinstance(item.get("logical_bytes"), int)
            or item.get("logical_bytes") <= 0
        ):
            raise CorpusCompactionError("receipt_invalid", "artifact receipt is invalid")
    if not isinstance(verification, dict):
        raise CorpusCompactionError("receipt_invalid", "verification receipt is invalid")
    reports = [verification.get(key) for key in ("rollback", "migrated_stage", "candidate")]
    if any(not isinstance(report, dict) for report in reports):
        raise CorpusCompactionError("receipt_invalid", "verification reports are incomplete")
    rollback, migrated, candidate = reports
    if rollback.get("user_version") not in {4, 5}:
        raise CorpusCompactionError("receipt_invalid", "rollback schema version is invalid")
    if rollback.get("user_version") == 4 and rollback.get("duplicate_index_present") is not True:
        raise CorpusCompactionError("receipt_invalid", "v4 rollback is missing its duplicate index")
    if migrated.get("user_version") != 5 or candidate.get("user_version") != 5:
        raise CorpusCompactionError("receipt_invalid", "candidate did not reach schema v5")
    for report in reports:
        if (
            report.get("integrity_check") != "ok"
            or report.get("foreign_key_violation_count") != 0
            or report.get("surviving_unique_index_present") is not True
        ):
            raise CorpusCompactionError("receipt_invalid", "database verification is incomplete")
    if migrated.get("duplicate_index_present") is not False or candidate.get("duplicate_index_present") is not False:
        raise CorpusCompactionError("receipt_invalid", "duplicate index survived staged migration")
    content_digests = [report.get("content", {}).get("content_sha256") for report in reports]
    query_digests = [report.get("query_probe", {}).get("result_sha256") for report in reports]
    if len(set(content_digests)) != 1 or not _is_digest(content_digests[0]):
        raise CorpusCompactionError("receipt_invalid", "content parity is not proven")
    if len(set(query_digests)) != 1 or not _is_digest(query_digests[0]):
        raise CorpusCompactionError("receipt_invalid", "query parity is not proven")
    activation = receipt.get("activation")
    rollback_plan = receipt.get("rollback")
    claims = receipt.get("claims")
    if (
        not isinstance(activation, dict)
        or activation.get("executed") is not False
        or activation.get("status") != "operator_required_not_executed"
        or not isinstance(rollback_plan, dict)
        or rollback_plan.get("retained") is not True
        or not isinstance(claims, dict)
        or claims.get("apfs_unique_extent_bytes") is not None
    ):
        raise CorpusCompactionError("receipt_invalid", "activation/rollback claim boundary is invalid")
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

    ``backup_method`` is either ``online_backup`` (safe with a live WAL corpus)
    or ``immutable_copy`` (allowed only when all SQLite sidecars are absent).
    The returned locator fields are deliberately outside the sealed receipt.
    """

    if backup_method not in {"online_backup", "immutable_copy"}:
        raise CorpusCompactionError("backup_method_invalid", "backup method is unsupported")
    for value, field in (
        (maximum_source_bytes, "maximum_source_bytes"),
        (maximum_content_rows, "maximum_content_rows"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise CorpusCompactionError("bound_invalid", "%s must be a positive integer" % field)
    started_at = completed_at or utc_now()
    at = _utc_datetime(started_at, "started_at")
    source = _absolute_real(source_database, "source database")
    stage_root = _absolute_real(staging_root, "staging root")
    source_details = _safe_regular(source, "source database")
    stage_details = _safe_private_directory(stage_root, "staging root")
    if source_details.st_size <= len(_SQLITE_HEADER) or source_details.st_size > maximum_source_bytes:
        raise CorpusCompactionError("source_bound_exceeded", "source database size is ineligible")
    if _inside(source, stage_root):
        raise CorpusCompactionError("unsafe_path", "source database cannot be inside staging root")
    capacity = _capacity_gate(
        capacity_receipt,
        source_details=source_details,
        staging_details=stage_details,
        at=at,
    )
    source_sha, source_after_hash = _hash_regular(
        source, expected=source_details, maximum_bytes=maximum_source_bytes
    )
    session = Path(tempfile.mkdtemp(prefix=".hapa-corpus-compaction-", dir=str(stage_root)))
    os.chmod(str(session), 0o700)
    rollback_path = session / ROLLBACK_NAME
    candidate_path = session / CANDIDATE_NAME
    receipt_path = session / RECEIPT_NAME
    staged_state = session / "staged-state"
    try:
        if backup_method == "online_backup":
            _online_backup(source, rollback_path)
        else:
            _immutable_snapshot(source, rollback_path, maximum_source_bytes)
        rollback_report = _database_report(
            rollback_path,
            allow_supported_prior=True,
            maximum_rows=maximum_content_rows,
        )
        staged_corpus = staged_state / "corpus"
        staged_corpus.mkdir(mode=0o700, parents=True)
        os.chmod(str(staged_state), 0o700)
        os.chmod(str(staged_corpus), 0o700)
        staged_database = staged_corpus / CORPUS_DATABASE_NAME
        _copy_exact(rollback_path, staged_database, maximum_source_bytes)
        staged_store = CorpusStore(
            staged_state,
            activate_storage_optimization=True,
        )
        staged_store.close()
        stage_connection: Optional[sqlite3.Connection] = None
        try:
            stage_connection = sqlite3.connect(str(staged_database), timeout=30.0)
            stage_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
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
        source_final_sha, source_final = _hash_regular(
            source, expected=source_after_hash, maximum_bytes=maximum_source_bytes
        )
        if source_final_sha != source_sha or _identity(source_final) != _identity(source_details):
            raise CorpusCompactionError(
                "source_changed", "source bytes or identity changed during staging"
            )
        rollback_artifact = _artifact_receipt(rollback_path, maximum_source_bytes)
        candidate_artifact = _artifact_receipt(candidate_path, maximum_source_bytes)
        shutil.rmtree(staged_state)
        _fsync_directory(session)
        finished_at = completed_at or utc_now()
        receipt: Dict[str, Any] = {
            "schema_version": COMPACTION_RECEIPT_SCHEMA,
            "started_at": started_at,
            "completed_at": finished_at,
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
                "schema_version_before": rollback_report["user_version"],
            },
            "capacity": capacity,
            "workflow": {
                "bounded_source_bytes": maximum_source_bytes,
                "bounded_content_rows": maximum_content_rows,
                "backup_method": backup_method,
                "consistent_rollback_snapshot": True,
                "migration_applied_only_to_staged_copy": True,
                "activate_storage_optimization_flag": True,
                "vacuum_into_new_file": True,
                "production_path_mutated": False,
                "automatic_swap_available": False,
            },
            "artifacts": {
                "rollback": rollback_artifact,
                "candidate": candidate_artifact,
            },
            "verification": {
                "rollback": rollback_report,
                "migrated_stage": migrated_report,
                "candidate": candidate_report,
                "content_parity": True,
                "query_parity": True,
                "schema_change_limited_to_operator_gated_v5": True,
            },
            "activation": {
                "status": "operator_required_not_executed",
                "executed": False,
                "atomic_primitive": "os.replace candidate onto canonical path on the same filesystem",
                "preconditions": [
                    "quiesce every corpus reader and writer",
                    "obtain a new live capacity receipt",
                    "verify canonical device, inode, size, mtime_ns, mode, and SHA-256 against source receipt",
                    "verify rollback and candidate SHA-256, mode 0600, and single-link identity",
                    "fsync candidate, rollback, and both parent directories",
                ],
                "operator_steps": [
                    "atomically replace the canonical database with the verified candidate",
                    "fsync the canonical parent directory",
                    "reopen through CorpusStore so WAL and custody checks are re-established",
                    "repeat integrity, foreign-key, schema, content, and query verification",
                    "retain rollback until post-activation review is explicitly accepted",
                ],
            },
            "rollback": {
                "retained": True,
                "artifact": ROLLBACK_NAME,
                "procedure": [
                    "quiesce every corpus reader and writer",
                    "copy the verified rollback artifact to a new mode-0600 restore candidate",
                    "fsync the restore candidate and parent",
                    "atomically replace the failed canonical database with the restore candidate",
                    "fsync the canonical parent and repeat all verification",
                ],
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
                "allocated_file_blocks_measured": False,
                "apfs_unique_extent_bytes": None,
                "apfs_unique_extent_status": "not_measured_not_claimed",
                "candidate_is_not_activated": True,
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


def cleanup_compaction_session(
    session_directory: Union[str, Path], receipt: Mapping[str, Any]
) -> Dict[str, Any]:
    """Remove only verified retained artifacts; never touch a corpus path."""

    sealed = validate_compaction_receipt(receipt)
    session = _absolute_real(session_directory, "compaction session")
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
    try:
        persisted = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CorpusCompactionError("cleanup_refused", "persisted receipt is unreadable") from exc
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
        "source_path_touched": False,
    }
