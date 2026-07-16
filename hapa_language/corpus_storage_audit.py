"""Reproducible physical/logical storage accounting for the canonical corpus."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import datetime as _datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .corpus import CORPUS_APPLICATION_ID, CORPUS_SCHEMA_VERSION
from .events import canonical_json, utc_now


STORAGE_AUDIT_SCHEMA = "hapa.language.corpus-storage-audit.v1"
MAX_ARTIFACT_FILES = 100000
_SQLITE_HEADER = b"SQLite format 3\x00"


class CorpusStorageAuditError(RuntimeError):
    """Corpus storage accounting could not be completed safely."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _allocated_bytes(details: os.stat_result) -> Optional[int]:
    blocks = getattr(details, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        # POSIX st_blocks is expressed in 512-byte units, including on macOS.
        return blocks * 512
    return None


def _regular_file(path: Path, field: str) -> os.stat_result:
    if path.is_symlink():
        raise CorpusStorageAuditError("unsafe_path", "%s cannot be a symbolic link" % field)
    try:
        details = path.stat()
    except OSError as exc:
        raise CorpusStorageAuditError("path_unavailable", "%s is unavailable" % field) from exc
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        raise CorpusStorageAuditError(
            "unsafe_path", "%s must be a single-link regular file" % field
        )
    return details


def _sidecar(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {
            "present": False,
            "logical_bytes": 0,
            "allocated_bytes": 0,
        }
    details = _regular_file(path, path.name)
    return {
        "present": True,
        "logical_bytes": details.st_size,
        "allocated_bytes": _allocated_bytes(details),
    }


def _artifact_totals(root: Optional[Path]) -> Dict[str, Any]:
    if root is None or not root.exists():
        return {
            "status": "not_supplied" if root is None else "root_missing",
            "file_count": 0,
            "logical_bytes": 0,
            "allocated_bytes": 0,
            "unique_extent_bytes": None,
            "unique_extent_status": "not_measured",
        }
    if root.is_symlink() or not root.is_dir():
        raise CorpusStorageAuditError(
            "unsafe_artifact_root", "artifact root must be a real directory"
        )
    file_count = 0
    logical = 0
    allocated: Optional[int] = 0
    for directory, names, files in os.walk(str(root), followlinks=False):
        current = Path(directory)
        for name in names:
            child = current / name
            if child.is_symlink():
                raise CorpusStorageAuditError(
                    "unsafe_artifact_root", "artifact tree contains a symbolic link"
                )
        for name in files:
            file_count += 1
            if file_count > MAX_ARTIFACT_FILES:
                raise CorpusStorageAuditError(
                    "artifact_count_unbounded", "artifact file count exceeds its audit bound"
                )
            child = current / name
            details = _regular_file(child, "artifact")
            logical += details.st_size
            blocks = _allocated_bytes(details)
            if blocks is None:
                allocated = None
            elif allocated is not None:
                allocated += blocks
    return {
        "status": "measured",
        "file_count": file_count,
        "logical_bytes": logical,
        "allocated_bytes": allocated,
        "unique_extent_bytes": None,
        "unique_extent_status": "portable_file_stats_cannot_prove_apfs_unique_extents",
    }


def _object_pages(connection: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], str]:
    try:
        rows = connection.execute(
            """
            SELECT d.name,COALESCE(m.type,'internal') AS object_type,
                   COUNT(*) AS page_count,SUM(d.pgsize) AS page_bytes,
                   SUM(d.payload) AS payload_bytes,SUM(d.unused) AS unused_bytes
            FROM dbstat AS d
            LEFT JOIN sqlite_master AS m ON m.name=d.name
            GROUP BY d.name,COALESCE(m.type,'internal')
            ORDER BY object_type,d.name
            """
        ).fetchall()
    except sqlite3.Error:
        return [], "sqlite_dbstat_unavailable"
    values = [
        {
            "name": str(row[0]),
            "object_type": str(row[1]),
            "page_count": int(row[2]),
            "page_bytes": int(row[3]),
            "payload_bytes": int(row[4]),
            "unused_bytes": int(row[5]),
        }
        for row in rows
    ]
    return values, "measured"


def _object_totals(objects: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    totals: Dict[str, Dict[str, int]] = {}
    for item in objects:
        kind = item["object_type"]
        bucket = totals.setdefault(
            kind,
            {"object_count": 0, "page_count": 0, "page_bytes": 0, "payload_bytes": 0, "unused_bytes": 0},
        )
        bucket["object_count"] += 1
        for field in ("page_count", "page_bytes", "payload_bytes", "unused_bytes"):
            bucket[field] += item[field]
    return {key: totals[key] for key in sorted(totals)}


def audit_corpus_storage(
    database_path: Path,
    *,
    artifact_root: Optional[Path] = None,
    measured_at: Optional[str] = None,
    include_object_breakdown: bool = True,
) -> Dict[str, Any]:
    """Measure one SQLite corpus and optional immutable-artifact tree read-only."""

    database = Path(database_path)
    before = _regular_file(database, "database")
    try:
        with database.open("rb") as source:
            header = source.read(len(_SQLITE_HEADER))
    except OSError as exc:
        raise CorpusStorageAuditError("database_unavailable", "database header is unreadable") from exc
    if header != _SQLITE_HEADER:
        raise CorpusStorageAuditError("database_invalid", "database has a foreign header")
    uri = database.resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise CorpusStorageAuditError("database_unavailable", "database could not be opened read-only") from exc
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        query_only = int(connection.execute("PRAGMA query_only").fetchone()[0])
        page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        objects, dbstat_status = _object_pages(connection)
    except sqlite3.Error as exc:
        raise CorpusStorageAuditError("database_invalid", "database accounting failed") from exc
    finally:
        if connection.in_transaction:
            connection.rollback()
        connection.close()
    after = _regular_file(database, "database")
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise CorpusStorageAuditError(
            "database_changed", "database identity or length changed during accounting"
        )
    wal = _sidecar(Path(str(database) + "-wal"))
    shm = _sidecar(Path(str(database) + "-shm"))
    artifacts = _artifact_totals(None if artifact_root is None else Path(artifact_root))
    database_allocated = _allocated_bytes(after)
    database_family_logical = after.st_size + wal["logical_bytes"] + shm["logical_bytes"]
    family_components = (database_allocated, wal["allocated_bytes"], shm["allocated_bytes"])
    database_family_allocated = (
        None if any(item is None for item in family_components) else sum(family_components)
    )
    artifact_logical = artifacts["logical_bytes"]
    amplification_basis_points = (
        None
        if artifact_logical <= 0
        else (database_family_logical * 10000 + artifact_logical - 1) // artifact_logical
    )
    measurement = measured_at or utc_now()
    if not isinstance(measurement, str) or not measurement.endswith("Z"):
        raise CorpusStorageAuditError("timestamp_invalid", "measured_at must be UTC")
    try:
        parsed_measurement = _datetime.datetime.fromisoformat(
            measurement[:-1] + "+00:00"
        )
    except ValueError as exc:
        raise CorpusStorageAuditError(
            "timestamp_invalid", "measured_at must be ISO-8601"
        ) from exc
    if parsed_measurement.tzinfo != _datetime.timezone.utc:
        raise CorpusStorageAuditError("timestamp_invalid", "measured_at must be UTC")
    basis: Dict[str, Any] = {
        "schema_version": STORAGE_AUDIT_SCHEMA,
        "measured_at": measurement,
        "database": {
            "path_disclosed": False,
            "filesystem_device": int(after.st_dev),
            "logical_bytes": int(after.st_size),
            "allocated_bytes": database_allocated,
            "unique_extent_bytes": None,
            "unique_extent_status": "portable_file_stats_cannot_prove_apfs_unique_extents",
            "page_size_bytes": page_size,
            "page_count": page_count,
            "freelist_page_count": freelist_count,
            "live_page_count": page_count - freelist_count,
            "page_accounted_bytes": page_size * page_count,
            "journal_mode": journal_mode,
            "query_only_verified": query_only == 1,
            "application_id": application_id,
            "user_version": user_version,
            "wal": wal,
            "shm": shm,
            "family_logical_bytes": database_family_logical,
            "family_allocated_bytes": database_family_allocated,
        },
        "sqlite_objects": {
            "status": dbstat_status,
            "totals_by_type": _object_totals(objects),
            "objects": objects if include_object_breakdown else [],
            "object_breakdown_included": bool(include_object_breakdown),
        },
        "immutable_artifacts": artifacts,
        "database_to_artifact_logical_amplification_basis_points": amplification_basis_points,
        "measurement_truth": {
            "logical_bytes_are_file_lengths": True,
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
            "apfs_clone_or_snapshot_unique_bytes_claimed": False,
            "database_was_opened_read_only": True,
            "receipt_is_measurement_not_optimization_or_recovery_proof": True,
        },
    }
    return {**basis, "receipt_sha256": _digest_json(basis)}


def _nonnegative_integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CorpusStorageAuditError(
            "receipt_invalid", "%s must be a non-negative integer" % field
        )
    return value


def _optional_nonnegative_integer(value: Any, field: str) -> Optional[int]:
    if value is None:
        return None
    return _nonnegative_integer(value, field)


def _validate_sidecar_receipt(value: Any, field: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {
        "present",
        "logical_bytes",
        "allocated_bytes",
    }:
        raise CorpusStorageAuditError(
            "receipt_invalid", "%s accounting is not closed" % field
        )
    present = value.get("present")
    if not isinstance(present, bool):
        raise CorpusStorageAuditError(
            "receipt_invalid", "%s presence must be boolean" % field
        )
    logical = _nonnegative_integer(value.get("logical_bytes"), field + ".logical_bytes")
    allocated = _optional_nonnegative_integer(
        value.get("allocated_bytes"), field + ".allocated_bytes"
    )
    if not present and (logical != 0 or allocated not in {0, None}):
        raise CorpusStorageAuditError(
            "receipt_invalid", "%s absent accounting must be zero" % field
        )
    return dict(value)


def _validate_sqlite_objects(value: Any) -> None:
    if not isinstance(value, Mapping) or set(value) != {
        "status",
        "totals_by_type",
        "objects",
        "object_breakdown_included",
    }:
        raise CorpusStorageAuditError(
            "receipt_invalid", "sqlite object accounting is not closed"
        )
    status = value.get("status")
    totals = value.get("totals_by_type")
    objects = value.get("objects")
    breakdown = value.get("object_breakdown_included")
    if (
        status not in {"measured", "sqlite_dbstat_unavailable"}
        or not isinstance(totals, Mapping)
        or not isinstance(objects, list)
        or not isinstance(breakdown, bool)
        or (not breakdown and objects)
        or (status == "sqlite_dbstat_unavailable" and (totals or objects))
    ):
        raise CorpusStorageAuditError(
            "receipt_invalid", "sqlite object accounting is inconsistent"
        )
    metric_fields = {
        "object_count",
        "page_count",
        "page_bytes",
        "payload_bytes",
        "unused_bytes",
    }
    for kind, bucket in totals.items():
        if (
            not isinstance(kind, str)
            or not kind
            or not isinstance(bucket, Mapping)
            or set(bucket) != metric_fields
        ):
            raise CorpusStorageAuditError(
                "receipt_invalid", "sqlite object totals are invalid"
            )
        for metric in metric_fields:
            _nonnegative_integer(bucket.get(metric), "sqlite_objects.%s.%s" % (kind, metric))
        if (
            bucket["page_bytes"] < bucket["payload_bytes"] + bucket["unused_bytes"]
            or bucket["object_count"] == 0
        ):
            raise CorpusStorageAuditError(
                "receipt_invalid", "sqlite object totals are inconsistent"
            )
    seen = set()
    recomputed: Dict[str, Dict[str, int]] = {}
    object_fields = {
        "name",
        "object_type",
        "page_count",
        "page_bytes",
        "payload_bytes",
        "unused_bytes",
    }
    for item in objects:
        if not isinstance(item, Mapping) or set(item) != object_fields:
            raise CorpusStorageAuditError(
                "receipt_invalid", "sqlite object entry is invalid"
            )
        name = item.get("name")
        kind = item.get("object_type")
        if (
            not isinstance(name, str)
            or not name
            or name in seen
            or not isinstance(kind, str)
            or not kind
        ):
            raise CorpusStorageAuditError(
                "receipt_invalid", "sqlite object identity is invalid"
            )
        seen.add(name)
        bucket = recomputed.setdefault(kind, {field: 0 for field in metric_fields})
        bucket["object_count"] += 1
        for metric in metric_fields - {"object_count"}:
            bucket[metric] += _nonnegative_integer(
                item.get(metric), "sqlite_objects.%s.%s" % (name, metric)
            )
        if item["page_bytes"] < item["payload_bytes"] + item["unused_bytes"]:
            raise CorpusStorageAuditError(
                "receipt_invalid", "sqlite object page accounting is inconsistent"
            )
    if breakdown and recomputed != dict(totals):
        raise CorpusStorageAuditError(
            "receipt_invalid", "sqlite object totals do not match their entries"
        )


def _validate_artifact_receipt(value: Any) -> Dict[str, Any]:
    fields = {
        "status",
        "file_count",
        "logical_bytes",
        "allocated_bytes",
        "unique_extent_bytes",
        "unique_extent_status",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise CorpusStorageAuditError(
            "receipt_invalid", "immutable artifact accounting is not closed"
        )
    status = value.get("status")
    file_count = _nonnegative_integer(value.get("file_count"), "artifacts.file_count")
    logical = _nonnegative_integer(value.get("logical_bytes"), "artifacts.logical_bytes")
    allocated = _optional_nonnegative_integer(
        value.get("allocated_bytes"), "artifacts.allocated_bytes"
    )
    if (
        status not in {"measured", "not_supplied", "root_missing"}
        or value.get("unique_extent_bytes") is not None
        or value.get("unique_extent_status")
        not in {
            "not_measured",
            "portable_file_stats_cannot_prove_apfs_unique_extents",
        }
        or (status != "measured" and (file_count != 0 or logical != 0 or allocated not in {0, None}))
    ):
        raise CorpusStorageAuditError(
            "receipt_invalid", "immutable artifact accounting is inconsistent"
        )
    return dict(value)


def validate_corpus_storage_audit(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CorpusStorageAuditError("receipt_invalid", "storage receipt must be an object")
    try:
        receipt = json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise CorpusStorageAuditError("receipt_invalid", "storage receipt is not JSON") from exc
    required = {
        "schema_version",
        "measured_at",
        "database",
        "sqlite_objects",
        "immutable_artifacts",
        "database_to_artifact_logical_amplification_basis_points",
        "measurement_truth",
        "receipt_sha256",
    }
    truth = receipt.get("measurement_truth")
    database = receipt.get("database")
    sqlite_objects = receipt.get("sqlite_objects")
    artifacts = receipt.get("immutable_artifacts")
    if (
        set(receipt) != required
        or receipt.get("schema_version") != STORAGE_AUDIT_SCHEMA
        or receipt.get("receipt_sha256")
        != _digest_json({key: item for key, item in receipt.items() if key != "receipt_sha256"})
        or not isinstance(database, Mapping)
        or set(database)
        != {
            "path_disclosed",
            "filesystem_device",
            "logical_bytes",
            "allocated_bytes",
            "unique_extent_bytes",
            "unique_extent_status",
            "page_size_bytes",
            "page_count",
            "freelist_page_count",
            "live_page_count",
            "page_accounted_bytes",
            "journal_mode",
            "query_only_verified",
            "application_id",
            "user_version",
            "wal",
            "shm",
            "family_logical_bytes",
            "family_allocated_bytes",
        }
        or database.get("path_disclosed") is not False
        or database.get("unique_extent_bytes") is not None
        or database.get("unique_extent_status")
        != "portable_file_stats_cannot_prove_apfs_unique_extents"
        or database.get("query_only_verified") is not True
        or not isinstance(truth, Mapping)
        or set(truth)
        != {
            "logical_bytes_are_file_lengths",
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership",
            "apfs_clone_or_snapshot_unique_bytes_claimed",
            "database_was_opened_read_only",
            "receipt_is_measurement_not_optimization_or_recovery_proof",
        }
        or truth.get("logical_bytes_are_file_lengths") is not True
        or truth.get("allocated_bytes_are_file_blocks_not_unique_extent_ownership") is not True
        or truth.get("apfs_clone_or_snapshot_unique_bytes_claimed") is not False
        or truth.get("database_was_opened_read_only") is not True
        or truth.get("receipt_is_measurement_not_optimization_or_recovery_proof") is not True
    ):
        raise CorpusStorageAuditError("receipt_invalid", "storage receipt truth or digest is invalid")
    measured_at = receipt.get("measured_at")
    if not isinstance(measured_at, str) or not measured_at.endswith("Z"):
        raise CorpusStorageAuditError("receipt_invalid", "storage receipt timestamp is invalid")
    try:
        measured = _datetime.datetime.fromisoformat(measured_at[:-1] + "+00:00")
    except ValueError as exc:
        raise CorpusStorageAuditError(
            "receipt_invalid", "storage receipt timestamp is invalid"
        ) from exc
    if measured.tzinfo != _datetime.timezone.utc:
        raise CorpusStorageAuditError("receipt_invalid", "storage receipt timestamp is invalid")
    filesystem_device = _nonnegative_integer(
        database.get("filesystem_device"), "database.filesystem_device"
    )
    logical = _nonnegative_integer(database.get("logical_bytes"), "database.logical_bytes")
    allocated = _optional_nonnegative_integer(
        database.get("allocated_bytes"), "database.allocated_bytes"
    )
    page_size = _nonnegative_integer(
        database.get("page_size_bytes"), "database.page_size_bytes"
    )
    page_count = _nonnegative_integer(database.get("page_count"), "database.page_count")
    freelist = _nonnegative_integer(
        database.get("freelist_page_count"), "database.freelist_page_count"
    )
    live_pages = _nonnegative_integer(
        database.get("live_page_count"), "database.live_page_count"
    )
    page_accounted = _nonnegative_integer(
        database.get("page_accounted_bytes"), "database.page_accounted_bytes"
    )
    application_id = _nonnegative_integer(
        database.get("application_id"), "database.application_id"
    )
    user_version = _nonnegative_integer(
        database.get("user_version"), "database.user_version"
    )
    family_logical = _nonnegative_integer(
        database.get("family_logical_bytes"), "database.family_logical_bytes"
    )
    family_allocated = _optional_nonnegative_integer(
        database.get("family_allocated_bytes"), "database.family_allocated_bytes"
    )
    wal = _validate_sidecar_receipt(database.get("wal"), "database.wal")
    shm = _validate_sidecar_receipt(database.get("shm"), "database.shm")
    if (
        page_size < 512
        or page_size > 65536
        or page_size & (page_size - 1)
        or freelist > page_count
        or live_pages != page_count - freelist
        or page_accounted != page_size * page_count
        or logical != page_accounted
        or family_logical != logical + wal["logical_bytes"] + shm["logical_bytes"]
        or application_id != CORPUS_APPLICATION_ID
        or not 1 <= user_version <= CORPUS_SCHEMA_VERSION
        or database.get("journal_mode")
        not in {"delete", "truncate", "persist", "memory", "wal", "off"}
    ):
        raise CorpusStorageAuditError(
            "receipt_invalid", "database storage accounting is inconsistent"
        )
    allocated_components = (allocated, wal["allocated_bytes"], shm["allocated_bytes"])
    expected_family_allocated = (
        None
        if any(item is None for item in allocated_components)
        else sum(allocated_components)
    )
    if family_allocated != expected_family_allocated:
        raise CorpusStorageAuditError(
            "receipt_invalid", "database allocated accounting is inconsistent"
        )
    _validate_sqlite_objects(sqlite_objects)
    validated_artifacts = _validate_artifact_receipt(artifacts)
    amplification = receipt.get("database_to_artifact_logical_amplification_basis_points")
    if amplification is not None:
        amplification = _nonnegative_integer(amplification, "amplification")
    artifact_logical = validated_artifacts["logical_bytes"]
    expected_amplification = (
        None
        if artifact_logical == 0
        else (family_logical * 10000 + artifact_logical - 1) // artifact_logical
    )
    if amplification != expected_amplification:
        raise CorpusStorageAuditError(
            "receipt_invalid", "database amplification accounting is inconsistent"
        )
    return receipt
