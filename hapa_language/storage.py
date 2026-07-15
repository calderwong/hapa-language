"""Partitioned SQLite event ledger and deterministic projections.

Private learner history and shareable public history live in different database
files.  Event rows, publication intents, and acknowledgement receipts are
append-only at the database layer.  Mutable current views are disposable
projections rebuilt from accepted history.
"""

import hashlib
import json
import os
import sqlite3
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .events import (
    GENESIS_DIGEST,
    PRIVATE_PRIVACY_CLASSES,
    PUBLIC_PRIVACY_CLASSES,
    canonical_json,
    event_digest,
    utc_now,
    validate_event,
)


PARTITIONS = frozenset({"private", "public"})
DATABASE_FILENAMES = {"private": "private.sqlite3", "public": "public.sqlite3"}
BUSY_TIMEOUT_MS = 5000
APPLICATION_ID = 0x484C4E47  # "HLNG"
STORAGE_SCHEMA_VERSION = 1

# Keys that identify raw or linkable learner struggle rather than an intentionally
# minimized public contribution.  Matching is case-insensitive and recursive.
PROHIBITED_PUBLIC_KEYS = frozenset(
    {
        "biometric_template",
        "camera_recording",
        "hesitation_pattern",
        "learner_email",
        "learner_id",
        "learner_profile",
        "mastery_evidence",
        "microphone_recording",
        "private_note",
        "private_notes",
        "raw_attempt",
        "raw_audio",
        "raw_transcript",
        "raw_video",
        "recording_bytes",
        "sensitive_attribute",
        "voiceprint",
    }
)
PRIVATE_CANARY_PREFIX = "HAPA_PRIVATE_CANARY_"


class StorageError(RuntimeError):
    """Raised for invalid or unsafe storage operations."""


def _absolute_without_final_resolution(path: Union[str, Path]) -> Path:
    """Normalize a selected root without following its final component."""

    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _directory_open_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def _file_open_flags(flags: int) -> int:
    return flags | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)


def _same_object(left: os.stat_result, right: os.stat_result) -> bool:
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _unsafe_storage_path(kind: str) -> None:
    raise StorageError("%s is unsafe" % kind)


def _open_state_root(path: Path, *, create: bool) -> Tuple[int, os.stat_result]:
    created = False
    try:
        details = path.lstat()
    except FileNotFoundError:
        if not create:
            _unsafe_storage_path("state root")
        try:
            path.mkdir(parents=True, mode=0o700)
            created = True
        except FileExistsError:
            pass
        except OSError:
            _unsafe_storage_path("state root")
        try:
            details = path.lstat()
        except OSError:
            _unsafe_storage_path("state root")
    except OSError:
        _unsafe_storage_path("state root")
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        _unsafe_storage_path("state root")
    try:
        descriptor = os.open(str(path), _directory_open_flags())
        opened = os.fstat(descriptor)
    except OSError:
        _unsafe_storage_path("state root")
    if not stat.S_ISDIR(opened.st_mode) or not _same_object(details, opened):
        os.close(descriptor)
        _unsafe_storage_path("state root")
    if created:
        os.fchmod(descriptor, 0o700)
        opened = os.fstat(descriptor)
    return descriptor, opened


def _canonical_pinned_state_root(
    path: Path, expected: os.stat_result
) -> Path:
    """Return the physical root only after its selected final entry was pinned."""

    descriptor = -1
    try:
        physical = path.resolve(strict=True)
        details = physical.lstat()
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            _unsafe_storage_path("state root")
        descriptor = os.open(str(physical), _directory_open_flags())
        opened = os.fstat(descriptor)
    except OSError:
        _unsafe_storage_path("state root")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not stat.S_ISDIR(opened.st_mode) or not _same_object(expected, opened):
        _unsafe_storage_path("state root")
    return physical


def _open_database_root(
    state_descriptor: int, *, create: bool
) -> Tuple[int, os.stat_result]:
    try:
        details = os.stat(
            "database", dir_fd=state_descriptor, follow_symlinks=False
        )
    except FileNotFoundError:
        if not create:
            _unsafe_storage_path("database root")
        try:
            os.mkdir("database", mode=0o700, dir_fd=state_descriptor)
        except FileExistsError:
            pass
        except OSError:
            _unsafe_storage_path("database root")
        try:
            details = os.stat(
                "database", dir_fd=state_descriptor, follow_symlinks=False
            )
        except OSError:
            _unsafe_storage_path("database root")
    except OSError:
        _unsafe_storage_path("database root")
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        _unsafe_storage_path("database root")
    try:
        descriptor = os.open(
            "database", _directory_open_flags(), dir_fd=state_descriptor
        )
        opened = os.fstat(descriptor)
    except OSError:
        _unsafe_storage_path("database root")
    if not stat.S_ISDIR(opened.st_mode) or not _same_object(details, opened):
        os.close(descriptor)
        _unsafe_storage_path("database root")
    return descriptor, opened


@dataclass(frozen=True)
class AppendReceipt:
    event_id: str
    digest: Optional[str]
    partition: str
    accepted: bool
    idempotent: bool
    quarantined: bool
    reason: Optional[str]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "digest": self.digest,
            "partition": self.partition,
            "accepted": self.accepted,
            "idempotent": self.idempotent,
            "quarantined": self.quarantined,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RebuildReceipt:
    partition: str
    event_count: int
    projection_count: int
    projection_digest: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "partition": self.partition,
            "event_count": self.event_count,
            "projection_count": self.projection_count,
            "projection_digest": self.projection_digest,
        }


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _assert_partition(partition: str) -> str:
    if partition not in PARTITIONS:
        raise StorageError("partition must be private or public")
    return partition


def scan_public_payload(payload: Any, path: str = "payload") -> Tuple[str, ...]:
    """Return machine-policy violations without mutating the payload."""

    violations: List[str] = []
    if isinstance(payload, Mapping):
        for raw_key, value in payload.items():
            key = str(raw_key)
            child_path = path + "." + key
            if key.casefold() in PROHIBITED_PUBLIC_KEYS:
                violations.append("prohibited_private_field:" + child_path)
            violations.extend(scan_public_payload(value, child_path))
    elif isinstance(payload, (list, tuple)):
        for index, value in enumerate(payload):
            violations.extend(scan_public_payload(value, "%s[%d]" % (path, index)))
    elif isinstance(payload, str) and PRIVATE_CANARY_PREFIX in payload:
        violations.append("private_canary:" + path)
    return tuple(sorted(set(violations)))


def validate_partition_policy(partition: str, event: Mapping[str, Any]) -> Tuple[str, ...]:
    partition = _assert_partition(partition)
    privacy = event.get("privacy_class")
    export = event.get("export_class")
    errors: List[str] = []
    if partition == "private":
        if privacy not in PRIVATE_PRIVACY_CLASSES:
            errors.append("public_event_in_private_partition")
        if export not in {"never", "private_backup"}:
            errors.append("private_event_has_public_export_class")
    else:
        if privacy not in PUBLIC_PRIVACY_CLASSES:
            errors.append("private_event_in_public_partition")
        if privacy in {"public_knowledge", "public_contribution"} and export != "public_feed":
            errors.append("public_event_export_class_mismatch")
        if privacy == "aggregate_research" and export != "consented_aggregate":
            errors.append("aggregate_event_export_class_mismatch")
        errors.extend(scan_public_payload(event.get("payload")))
        if privacy == "aggregate_research":
            payload = event.get("payload")
            consent = payload.get("consent") if isinstance(payload, Mapping) else None
            if not isinstance(consent, Mapping) or consent.get("allowed") is not True:
                errors.append("aggregate_consent_required")
            if not isinstance(consent, Mapping) or consent.get("cohort_safe") is not True:
                errors.append("aggregate_cohort_safety_required")
    return tuple(sorted(set(errors)))


COMMON_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    aggregate_type TEXT NOT NULL,
    aggregate_version INTEGER NOT NULL CHECK (aggregate_version >= 1),
    feed_id TEXT NOT NULL,
    feed_sequence INTEGER NOT NULL CHECK (feed_sequence >= 0),
    previous_digest TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    privacy_class TEXT NOT NULL,
    export_class TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    key_id TEXT,
    signature TEXT,
    verification_status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    UNIQUE (feed_id, feed_sequence)
);
CREATE INDEX IF NOT EXISTS events_aggregate_idx
    ON events (aggregate_type, aggregate_id, aggregate_version);
CREATE INDEX IF NOT EXISTS events_feed_idx
    ON events (feed_id, feed_sequence);
CREATE INDEX IF NOT EXISTS events_time_idx
    ON events (occurred_at, event_id);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;
CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events BEGIN
    SELECT RAISE(ABORT, 'events are immutable');
END;

CREATE TABLE IF NOT EXISTS event_quarantine (
    quarantine_id TEXT PRIMARY KEY,
    incoming_event_id TEXT,
    incoming_digest TEXT,
    reason TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    quarantined_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS quarantine_event_idx
    ON event_quarantine (incoming_event_id, quarantined_at);
CREATE TRIGGER IF NOT EXISTS quarantine_no_update
BEFORE UPDATE ON event_quarantine BEGIN
    SELECT RAISE(ABORT, 'quarantine is immutable');
END;
CREATE TRIGGER IF NOT EXISTS quarantine_no_delete
BEFORE DELETE ON event_quarantine BEGIN
    SELECT RAISE(ABORT, 'quarantine is immutable');
END;

CREATE TABLE IF NOT EXISTS projections (
    object_id TEXT PRIMARY KEY,
    object_type TEXT NOT NULL,
    object_version INTEGER NOT NULL CHECK (object_version >= 1),
    operation TEXT NOT NULL CHECK (operation IN ('upsert', 'tombstone', 'retract')),
    source_event_id TEXT NOT NULL REFERENCES events(event_id),
    source_sort_key TEXT NOT NULL,
    state_json TEXT NOT NULL,
    state_digest TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS projections_type_idx
    ON projections (object_type, object_id);
"""


PRIVATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS learner_private_state (
    learner_id TEXT PRIMARY KEY,
    source_event_id TEXT NOT NULL REFERENCES events(event_id),
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


PUBLIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS public_catalog_state (
    object_id TEXT PRIMARY KEY,
    source_event_id TEXT NOT NULL REFERENCES events(event_id),
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publication_outbox (
    intent_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id),
    event_digest TEXT NOT NULL,
    audience TEXT NOT NULL,
    license TEXT NOT NULL,
    identity_mode TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS outbox_no_update
BEFORE UPDATE ON publication_outbox BEGIN
    SELECT RAISE(ABORT, 'publication intents are immutable');
END;
CREATE TRIGGER IF NOT EXISTS outbox_no_delete
BEFORE DELETE ON publication_outbox BEGIN
    SELECT RAISE(ABORT, 'publication intents are immutable');
END;

CREATE TABLE IF NOT EXISTS publication_acknowledgements (
    acknowledgement_id TEXT PRIMARY KEY,
    intent_id TEXT NOT NULL UNIQUE REFERENCES publication_outbox(intent_id),
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id),
    event_digest TEXT NOT NULL,
    feed_key TEXT NOT NULL,
    block_index INTEGER NOT NULL CHECK (block_index >= 0),
    feed_length INTEGER NOT NULL CHECK (feed_length > block_index),
    receipt_digest TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    acknowledged_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS acknowledgement_no_update
BEFORE UPDATE ON publication_acknowledgements BEGIN
    SELECT RAISE(ABORT, 'publication acknowledgements are immutable');
END;
CREATE TRIGGER IF NOT EXISTS acknowledgement_no_delete
BEFORE DELETE ON publication_acknowledgements BEGIN
    SELECT RAISE(ABORT, 'publication acknowledgements are immutable');
END;

CREATE TABLE IF NOT EXISTS acknowledgement_quarantine (
    quarantine_id TEXT PRIMARY KEY,
    event_id TEXT,
    reason TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    quarantined_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS acknowledgement_quarantine_no_update
BEFORE UPDATE ON acknowledgement_quarantine BEGIN
    SELECT RAISE(ABORT, 'acknowledgement quarantine is immutable');
END;
CREATE TRIGGER IF NOT EXISTS acknowledgement_quarantine_no_delete
BEFORE DELETE ON acknowledgement_quarantine BEGIN
    SELECT RAISE(ABORT, 'acknowledgement quarantine is immutable');
END;
"""


class Storage:
    """Own the private/public ledger files for one local Hapa Language state root."""

    def __init__(
        self, state_root: Union[str, Path], *, busy_timeout_ms: int = BUSY_TIMEOUT_MS
    ) -> None:
        self.state_root = _absolute_without_final_resolution(state_root)
        state_descriptor = -1
        database_descriptor = -1
        try:
            state_descriptor, state_details = _open_state_root(
                self.state_root, create=True
            )
            database_descriptor, database_details = _open_database_root(
                state_descriptor, create=True
            )
            self.state_root = _canonical_pinned_state_root(
                self.state_root, state_details
            )
            self._state_root_identity = (state_details.st_dev, state_details.st_ino)
            self._database_root_identity = (
                database_details.st_dev,
                database_details.st_ino,
            )
        finally:
            if database_descriptor >= 0:
                os.close(database_descriptor)
            if state_descriptor >= 0:
                os.close(state_descriptor)
        self.database_root = self.state_root / "database"
        self.busy_timeout_ms = int(busy_timeout_ms)
        if self.busy_timeout_ms < 1:
            raise ValueError("busy_timeout_ms must be positive")
        self.paths = {
            partition: self.database_root / filename
            for partition, filename in DATABASE_FILENAMES.items()
        }
        # Refuse foreign or future databases before initializing either
        # partition.  This preflight is deliberately read-only and immutable:
        # normal ``connect`` enables WAL and repairs permissions, both of which
        # would mutate a database that this runtime does not own.
        for partition in sorted(PARTITIONS):
            self._preflight_migration(partition)
        self._chmod_database_root()
        for partition in sorted(PARTITIONS):
            self._migrate(partition)

    def path(self, partition: str) -> Path:
        return self.paths[_assert_partition(partition)]

    def _open_validated_roots(self) -> Tuple[int, int]:
        state_descriptor = -1
        database_descriptor = -1
        try:
            state_descriptor, state_details = _open_state_root(
                self.state_root, create=False
            )
            if (state_details.st_dev, state_details.st_ino) != self._state_root_identity:
                _unsafe_storage_path("state root")
            database_descriptor, database_details = _open_database_root(
                state_descriptor, create=False
            )
            if (
                database_details.st_dev,
                database_details.st_ino,
            ) != self._database_root_identity:
                _unsafe_storage_path("database root")
            return state_descriptor, database_descriptor
        except Exception:
            if database_descriptor >= 0:
                os.close(database_descriptor)
            if state_descriptor >= 0:
                os.close(state_descriptor)
            raise

    @staticmethod
    def _safe_database_entry(details: os.stat_result) -> bool:
        return (
            stat.S_ISREG(details.st_mode)
            and details.st_nlink == 1
            and (
                not hasattr(os, "geteuid")
                or details.st_uid == os.geteuid()
            )
        )

    def _chmod_database_root(self) -> None:
        state_descriptor, database_descriptor = self._open_validated_roots()
        try:
            os.fchmod(database_descriptor, 0o700)
        finally:
            os.close(database_descriptor)
            os.close(state_descriptor)

    def _database_entry_details(
        self, partition: str, *, suffix: str = "", required: bool = False
    ) -> Optional[os.stat_result]:
        partition = _assert_partition(partition)
        name = DATABASE_FILENAMES[partition] + suffix
        state_descriptor, database_descriptor = self._open_validated_roots()
        try:
            try:
                details = os.stat(
                    name,
                    dir_fd=database_descriptor,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                if required:
                    _unsafe_storage_path("database path")
                return None
            except OSError:
                _unsafe_storage_path("database path")
            if stat.S_ISLNK(details.st_mode) or not self._safe_database_entry(details):
                _unsafe_storage_path("database path")
            return details
        finally:
            os.close(database_descriptor)
            os.close(state_descriptor)

    def _validate_database_sidecars(self, partition: str) -> None:
        for suffix in ("-journal", "-shm", "-wal"):
            self._database_entry_details(partition, suffix=suffix)

    def _ensure_database_file(self, partition: str) -> os.stat_result:
        partition = _assert_partition(partition)
        existing = self._database_entry_details(partition)
        if existing is not None:
            return existing
        name = DATABASE_FILENAMES[partition]
        state_descriptor, database_descriptor = self._open_validated_roots()
        descriptor: Optional[int] = None
        try:
            try:
                descriptor = os.open(
                    name,
                    _file_open_flags(os.O_RDWR | os.O_CREAT | os.O_EXCL),
                    0o600,
                    dir_fd=database_descriptor,
                )
            except FileExistsError:
                descriptor = None
            except OSError:
                _unsafe_storage_path("database path")
            if descriptor is not None:
                details = os.fstat(descriptor)
                if not self._safe_database_entry(details):
                    _unsafe_storage_path("database path")
                os.fchmod(descriptor, 0o600)
            return self._database_entry_details(partition, required=True)  # type: ignore[return-value]
        finally:
            if descriptor is not None:
                os.close(descriptor)
            os.close(database_descriptor)
            os.close(state_descriptor)

    def _chmod_database_file(self, partition: str, expected: os.stat_result) -> None:
        name = DATABASE_FILENAMES[_assert_partition(partition)]
        state_descriptor, database_descriptor = self._open_validated_roots()
        descriptor = -1
        try:
            try:
                descriptor = os.open(
                    name,
                    _file_open_flags(os.O_RDONLY),
                    dir_fd=database_descriptor,
                )
                opened = os.fstat(descriptor)
            except OSError:
                _unsafe_storage_path("database path")
            if (
                not self._safe_database_entry(opened)
                or not _same_object(opened, expected)
            ):
                _unsafe_storage_path("database path")
            os.fchmod(descriptor, 0o600)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            os.close(database_descriptor)
            os.close(state_descriptor)

    def connect(self, partition: str) -> sqlite3.Connection:
        path = self.path(partition)
        details = self._database_entry_details(partition, required=True)
        assert details is not None
        self._validate_database_sidecars(partition)
        connection = sqlite3.connect(
            str(path), timeout=self.busy_timeout_ms / 1000.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        current = self._database_entry_details(partition, required=True)
        assert current is not None
        if not _same_object(current, details):
            connection.close()
            _unsafe_storage_path("database path")
        self._validate_database_sidecars(partition)
        self._chmod_database_file(partition, details)
        return connection

    @staticmethod
    def _execute_schema(connection: sqlite3.Connection, script: str) -> None:
        """Execute a schema script without ``executescript``'s implicit commit."""

        pending = ""
        for line in script.splitlines():
            pending += line + "\n"
            if sqlite3.complete_statement(pending):
                statement = pending.strip()
                if statement:
                    connection.execute(statement)
                pending = ""
        if pending.strip():
            raise StorageError("database_migration_script_incomplete")

    @staticmethod
    def _migration_metadata(
        connection: sqlite3.Connection, partition: str
    ) -> Tuple[int, int, Tuple[int, ...]]:
        try:
            application_id = int(
                connection.execute("PRAGMA application_id").fetchone()[0]
            )
            user_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            table = connection.execute(
                "SELECT type FROM sqlite_master WHERE name = 'schema_migrations'"
            ).fetchone()
            if table is None:
                versions: Tuple[int, ...] = ()
            else:
                if table[0] != "table":
                    raise StorageError(
                        "database_migration_metadata_invalid: partition=%s reason=not_table"
                        % partition
                    )
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(schema_migrations)"
                    ).fetchall()
                }
                if not {"version", "applied_at"}.issubset(columns):
                    raise StorageError(
                        "database_migration_metadata_invalid: partition=%s reason=columns"
                        % partition
                    )
                versions = tuple(
                    sorted(
                        int(row[0])
                        for row in connection.execute(
                            "SELECT version FROM schema_migrations ORDER BY version"
                        ).fetchall()
                    )
                )
            return application_id, user_version, versions
        except StorageError:
            raise
        except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
            raise StorageError(
                "database_migration_metadata_unreadable: partition=%s cause=%s"
                % (partition, exc.__class__.__name__)
            ) from exc

    @staticmethod
    def _validate_migration_metadata(
        partition: str,
        application_id: int,
        user_version: int,
        versions: Sequence[int],
    ) -> None:
        if application_id not in {0, APPLICATION_ID}:
            raise StorageError(
                "database_application_id_mismatch: partition=%s expected=%d actual=%d"
                % (partition, APPLICATION_ID, application_id)
            )
        newest = max(versions, default=0)
        if user_version > STORAGE_SCHEMA_VERSION or newest > STORAGE_SCHEMA_VERSION:
            raise StorageError(
                "database_schema_newer_than_runtime: partition=%s supported=%d actual=%d"
                % (partition, STORAGE_SCHEMA_VERSION, max(user_version, newest))
            )
        if user_version < 0 or any(version < 1 for version in versions):
            raise StorageError(
                "database_migration_metadata_invalid: partition=%s reason=version_range"
                % partition
            )
        if application_id == 0 and (user_version != 0 or versions):
            raise StorageError(
                "database_migration_metadata_invalid: partition=%s reason=unowned_versioned"
                % partition
            )
        expected = tuple(range(1, user_version + 1))
        if tuple(versions) != expected:
            raise StorageError(
                "database_migration_metadata_invalid: partition=%s reason=version_history"
                % partition
            )

    def _preflight_migration(self, partition: str) -> None:
        partition = _assert_partition(partition)
        path = self.path(partition)
        details = self._database_entry_details(partition)
        if details is None:
            return
        self._validate_database_sidecars(partition)
        if details.st_size == 0:
            return
        try:
            connection = sqlite3.connect(
                path.as_uri() + "?mode=ro&immutable=1",
                uri=True,
                isolation_level=None,
            )
        except sqlite3.Error as exc:
            raise StorageError(
                "database_migration_metadata_unreadable: partition=%s cause=%s"
                % (partition, exc.__class__.__name__)
            ) from exc
        try:
            metadata = self._migration_metadata(connection, partition)
            self._validate_migration_metadata(partition, *metadata)
            current = self._database_entry_details(partition, required=True)
            assert current is not None
            if not _same_object(current, details):
                _unsafe_storage_path("database path")
        finally:
            connection.close()

    def _migrate(self, partition: str) -> None:
        partition = _assert_partition(partition)
        path = self.path(partition)
        details = self._ensure_database_file(partition)
        self._validate_database_sidecars(partition)
        connection = sqlite3.connect(
            str(path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        try:
            connection.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
            metadata = self._migration_metadata(connection, partition)
            self._validate_migration_metadata(partition, *metadata)
            connection.execute("BEGIN IMMEDIATE")
            if metadata[0] == 0:
                connection.execute("PRAGMA application_id = %d" % APPLICATION_ID)
            self._execute_schema(connection, COMMON_SCHEMA)
            self._execute_schema(
                connection, PRIVATE_SCHEMA if partition == "private" else PUBLIC_SCHEMA
            )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (STORAGE_SCHEMA_VERSION, utc_now()),
            )
            connection.execute("PRAGMA user_version = %d" % STORAGE_SCHEMA_VERSION)
            migrated = self._migration_metadata(connection, partition)
            self._validate_migration_metadata(partition, *migrated)
            if migrated != (
                APPLICATION_ID,
                STORAGE_SCHEMA_VERSION,
                tuple(range(1, STORAGE_SCHEMA_VERSION + 1)),
            ):
                raise StorageError(
                    "database_migration_metadata_invalid: partition=%s reason=postcondition"
                    % partition
                )
            connection.commit()
            current = self._database_entry_details(partition, required=True)
            assert current is not None
            if not _same_object(current, details):
                _unsafe_storage_path("database path")
            self._validate_database_sidecars(partition)
            self._chmod_database_file(partition, details)
        except StorageError:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise StorageError(
                "database_migration_failed: partition=%s cause=%s"
                % (partition, exc.__class__.__name__)
            ) from exc
        finally:
            connection.close()

    @staticmethod
    def _quarantine(
        connection: sqlite3.Connection, event: Mapping[str, Any], reason: str
    ) -> AppendReceipt:
        incoming_id = str(event.get("event_id") or "unknown")
        incoming_digest = event.get("digest")
        try:
            envelope_json = canonical_json(event)
        except (TypeError, ValueError):
            envelope_json = canonical_json({"unserializable_event_id": incoming_id})
        connection.execute(
            """
            INSERT INTO event_quarantine(
                quarantine_id, incoming_event_id, incoming_digest, reason,
                envelope_json, quarantined_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "urn:hapa:language:quarantine:" + str(uuid.uuid4()),
                incoming_id,
                str(incoming_digest) if incoming_digest is not None else None,
                reason,
                envelope_json,
                utc_now(),
            ),
        )
        return AppendReceipt(
            incoming_id,
            str(incoming_digest) if incoming_digest is not None else None,
            "",  # replaced by caller
            False,
            False,
            True,
            reason,
        )

    def _cross_partition_event(self, partition: str, event_id: str) -> Optional[sqlite3.Row]:
        other = "public" if partition == "private" else "private"
        connection = self.connect(other)
        try:
            return connection.execute(
                "SELECT event_id, digest FROM events WHERE event_id = ?", (event_id,)
            ).fetchone()
        finally:
            connection.close()

    def append_event(
        self,
        partition: str,
        event: Mapping[str, Any],
        *,
        verifier: Optional[Any] = None,
        raise_on_quarantine: bool = False,
    ) -> AppendReceipt:
        """Append once, replay idempotently, or retain the rejected envelope."""

        partition = _assert_partition(partition)
        event_id = str(event.get("event_id") or "unknown")
        require_signature = partition == "public"
        structural = validate_event(
            event, verifier=verifier, require_signature=require_signature
        )
        policy_errors = validate_partition_policy(partition, event)
        preliminary_errors = tuple(structural.errors) + tuple(policy_errors)

        connection = self.connect(partition)
        receipt: AppendReceipt
        try:
            connection.execute("BEGIN IMMEDIATE")
            if preliminary_errors:
                raw = self._quarantine(
                    connection, event, ";".join(sorted(set(preliminary_errors)))
                )
                receipt = AppendReceipt(
                    raw.event_id,
                    raw.digest,
                    partition,
                    raw.accepted,
                    raw.idempotent,
                    raw.quarantined,
                    raw.reason,
                )
                connection.commit()
            else:
                existing = connection.execute(
                    "SELECT digest FROM events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if existing is not None:
                    if existing["digest"] == event.get("digest"):
                        receipt = AppendReceipt(
                            event_id,
                            str(event["digest"]),
                            partition,
                            True,
                            True,
                            False,
                            None,
                        )
                    else:
                        raw = self._quarantine(
                            connection, event, "duplicate_event_id_different_digest"
                        )
                        receipt = AppendReceipt(
                            raw.event_id,
                            raw.digest,
                            partition,
                            False,
                            False,
                            True,
                            raw.reason,
                        )
                    connection.commit()
                elif self._cross_partition_event(partition, event_id) is not None:
                    raw = self._quarantine(
                        connection, event, "event_id_crosses_privacy_partition"
                    )
                    receipt = AppendReceipt(
                        raw.event_id,
                        raw.digest,
                        partition,
                        False,
                        False,
                        True,
                        raw.reason,
                    )
                    connection.commit()
                else:
                    previous = connection.execute(
                        """
                        SELECT feed_sequence, digest FROM events
                        WHERE feed_id = ? ORDER BY feed_sequence DESC LIMIT 1
                        """,
                        (event["feed_id"],),
                    ).fetchone()
                    expected_sequence = 0 if previous is None else previous["feed_sequence"] + 1
                    expected_parent = GENESIS_DIGEST if previous is None else previous["digest"]
                    chain = validate_event(
                        event,
                        expected_previous_digest=expected_parent,
                        expected_sequence=expected_sequence,
                        verifier=verifier,
                        require_signature=require_signature,
                    )
                    if not chain.ok:
                        raw = self._quarantine(
                            connection, event, ";".join(sorted(set(chain.errors)))
                        )
                        receipt = AppendReceipt(
                            raw.event_id,
                            raw.digest,
                            partition,
                            False,
                            False,
                            True,
                            raw.reason,
                        )
                        connection.commit()
                    else:
                        envelope_json = canonical_json(event)
                        connection.execute(
                            """
                            INSERT INTO events(
                                event_id, digest, event_type, aggregate_id,
                                aggregate_type, aggregate_version, feed_id,
                                feed_sequence, previous_digest, payload_digest,
                                actor_id, privacy_class, export_class, occurred_at,
                                schema_version, key_id, signature,
                                verification_status, payload_json, envelope_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                event["event_id"],
                                event["digest"],
                                event["event_type"],
                                event["aggregate_id"],
                                event["aggregate_type"],
                                event["aggregate_version"],
                                event["feed_id"],
                                event["feed_sequence"],
                                event["previous_digest"],
                                event["payload_digest"],
                                event["actor_id"],
                                event["privacy_class"],
                                event["export_class"],
                                event["occurred_at"],
                                event["schema_version"],
                                event.get("key_id"),
                                event.get("signature"),
                                "verified" if require_signature else "local_chain",
                                canonical_json(event["payload"]),
                                envelope_json,
                            ),
                        )
                        self._apply_projection(connection, event)
                        connection.commit()
                        receipt = AppendReceipt(
                            event_id,
                            str(event["digest"]),
                            partition,
                            True,
                            False,
                            False,
                            None,
                        )
        except sqlite3.IntegrityError as exc:
            connection.rollback()
            connection.execute("BEGIN IMMEDIATE")
            raw = self._quarantine(connection, event, "sqlite_integrity:" + str(exc))
            connection.commit()
            receipt = AppendReceipt(
                raw.event_id,
                raw.digest,
                partition,
                False,
                False,
                True,
                raw.reason,
            )
        finally:
            connection.close()
        if receipt.quarantined and raise_on_quarantine:
            raise StorageError(receipt.reason or "event quarantined")
        return receipt

    @staticmethod
    def _projection_spec(event: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            return None
        projection = payload.get("projection")
        return projection if isinstance(projection, Mapping) else None

    @classmethod
    def _apply_projection(
        cls, connection: sqlite3.Connection, event: Mapping[str, Any]
    ) -> None:
        projection = cls._projection_spec(event)
        if projection is None:
            return
        object_id = projection.get("object_id")
        object_type = projection.get("object_type")
        version = projection.get("version")
        operation = projection.get("operation", "upsert")
        state = projection.get("state", {})
        if (
            not isinstance(object_id, str)
            or not object_id
            or not isinstance(object_type, str)
            or not object_type
            or not isinstance(version, int)
            or isinstance(version, bool)
            or version < 1
            or operation not in {"upsert", "tombstone", "retract"}
            or not isinstance(state, Mapping)
        ):
            raise StorageError("event projection contract is invalid")
        state_json = canonical_json(state)
        sort_key = "%020d|%s|%s|%020d|%s" % (
            version,
            event["occurred_at"],
            event["feed_id"],
            event["feed_sequence"],
            event["event_id"],
        )
        connection.execute(
            """
            INSERT INTO projections(
                object_id, object_type, object_version, operation,
                source_event_id, source_sort_key, state_json, state_digest,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(object_id) DO UPDATE SET
                object_type = excluded.object_type,
                object_version = excluded.object_version,
                operation = excluded.operation,
                source_event_id = excluded.source_event_id,
                source_sort_key = excluded.source_sort_key,
                state_json = excluded.state_json,
                state_digest = excluded.state_digest,
                updated_at = excluded.updated_at
            WHERE excluded.source_sort_key > projections.source_sort_key
            """,
            (
                object_id,
                object_type,
                version,
                operation,
                event["event_id"],
                sort_key,
                state_json,
                _sha256(state_json),
                event["occurred_at"],
            ),
        )

    def rebuild_projections(self, partition: str) -> RebuildReceipt:
        partition = _assert_partition(partition)
        connection = self.connect(partition)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM projections")
            rows = connection.execute(
                """
                SELECT envelope_json FROM events
                ORDER BY occurred_at, feed_id, feed_sequence, event_id
                """
            ).fetchall()
            for row in rows:
                self._apply_projection(connection, json.loads(row["envelope_json"]))
            connection.commit()
            digest, count = self._projection_digest(connection)
            return RebuildReceipt(partition, len(rows), count, digest)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _projection_digest(connection: sqlite3.Connection) -> Tuple[str, int]:
        rows = connection.execute(
            """
            SELECT object_id, object_type, object_version, operation,
                   source_event_id, state_json, state_digest
            FROM projections ORDER BY object_id
            """
        ).fetchall()
        values = [dict(row) for row in rows]
        return _sha256(canonical_json(values)), len(values)

    def projection_digest(self, partition: str) -> str:
        connection = self.connect(_assert_partition(partition))
        try:
            return self._projection_digest(connection)[0]
        finally:
            connection.close()

    def projection(self, partition: str, object_id: str) -> Optional[Dict[str, Any]]:
        connection = self.connect(_assert_partition(partition))
        try:
            row = connection.execute(
                "SELECT * FROM projections WHERE object_id = ?", (object_id,)
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["state"] = json.loads(result.pop("state_json"))
            return result
        finally:
            connection.close()

    def events(
        self, partition: str, *, feed_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        connection = self.connect(_assert_partition(partition))
        try:
            if feed_id is None:
                rows = connection.execute(
                    """
                    SELECT envelope_json FROM events
                    ORDER BY occurred_at, feed_id, feed_sequence, event_id
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT envelope_json FROM events WHERE feed_id = ?
                    ORDER BY feed_sequence
                    """,
                    (feed_id,),
                ).fetchall()
            return [json.loads(row["envelope_json"]) for row in rows]
        finally:
            connection.close()

    def quarantine(self, partition: str) -> List[Dict[str, Any]]:
        connection = self.connect(_assert_partition(partition))
        try:
            rows = connection.execute(
                "SELECT * FROM event_quarantine ORDER BY quarantined_at, quarantine_id"
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def verify_chains(
        self, partition: str, *, verifier: Optional[Any] = None
    ) -> Dict[str, Any]:
        partition = _assert_partition(partition)
        grouped: Dict[str, List[Mapping[str, Any]]] = {}
        for event in self.events(partition):
            grouped.setdefault(str(event["feed_id"]), []).append(event)
        errors: List[Dict[str, Any]] = []
        checked = 0
        for feed_id, feed_events in sorted(grouped.items()):
            ordered = sorted(feed_events, key=lambda item: int(item["feed_sequence"]))
            previous = GENESIS_DIGEST
            for sequence, event in enumerate(ordered):
                result = validate_event(
                    event,
                    expected_previous_digest=previous,
                    expected_sequence=sequence,
                    verifier=verifier,
                    require_signature=partition == "public",
                )
                checked += 1
                if not result.ok:
                    errors.append(
                        {
                            "feed_id": feed_id,
                            "event_id": event.get("event_id"),
                            "errors": list(result.errors),
                        }
                    )
                previous = str(event.get("digest"))
        return {
            "ok": not errors,
            "partition": partition,
            "events_checked": checked,
            "errors": errors,
        }

    def queue_publication(
        self,
        event_id: str,
        *,
        audience: str,
        license_id: str,
        identity_mode: str,
        intent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (event_id, audience, license_id, identity_mode)
        ):
            raise StorageError("publication policy fields must be non-empty")
        connection = self.connect("public")
        try:
            connection.execute("BEGIN IMMEDIATE")
            event = connection.execute(
                """
                SELECT event_id, digest, privacy_class, verification_status, payload_json
                FROM events WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
            if event is None:
                raise StorageError("public event does not exist")
            if event["verification_status"] != "verified":
                raise StorageError("public event signature is not verified")
            violations = scan_public_payload(json.loads(event["payload_json"]))
            if violations:
                raise StorageError("publication privacy scan failed: " + ";".join(violations))
            chosen_intent = intent_id or (
                "urn:hapa:language:publication:" + str(uuid.uuid4())
            )
            existing = connection.execute(
                "SELECT * FROM publication_outbox WHERE event_id = ?", (event_id,)
            ).fetchone()
            if existing is not None:
                if (
                    existing["audience"] != audience
                    or existing["license"] != license_id
                    or existing["identity_mode"] != identity_mode
                ):
                    raise StorageError(
                        "publication intent already exists with different policy"
                    )
                connection.commit()
                return self._publication_row(connection, event_id)
            connection.execute(
                """
                INSERT INTO publication_outbox(
                    intent_id, event_id, event_digest, audience, license,
                    identity_mode, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chosen_intent,
                    event_id,
                    event["digest"],
                    audience,
                    license_id,
                    identity_mode,
                    utc_now(),
                ),
            )
            connection.commit()
            return self._publication_row(connection, event_id)
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _publication_row(
        connection: sqlite3.Connection, event_id: str
    ) -> Dict[str, Any]:
        row = connection.execute(
            """
            SELECT o.*, a.acknowledgement_id, a.feed_key, a.block_index,
                   a.feed_length, a.receipt_digest, a.acknowledged_at
            FROM publication_outbox o
            LEFT JOIN publication_acknowledgements a ON a.intent_id = o.intent_id
            WHERE o.event_id = ?
            """,
            (event_id,),
        ).fetchone()
        if row is None:
            return {
                "event_id": event_id,
                "state": "local-only",
                "acknowledged": False,
            }
        result = dict(row)
        result["acknowledged"] = result["acknowledgement_id"] is not None
        result["state"] = (
            "acknowledged" if result["acknowledged"] else "local-unacknowledged"
        )
        return result

    def publication_state(self, event_id: str) -> Dict[str, Any]:
        connection = self.connect("public")
        try:
            return self._publication_row(connection, event_id)
        finally:
            connection.close()

    def acknowledge_publication(
        self, event_id: str, receipt: Mapping[str, Any]
    ) -> Dict[str, Any]:
        required = {"feed_key", "block_index", "feed_length", "event_id", "digest"}
        if not required.issubset(receipt):
            raise StorageError("acknowledgement receipt is incomplete")
        if receipt.get("event_id") != event_id:
            raise StorageError("acknowledgement event identity mismatch")
        if (
            not isinstance(receipt.get("block_index"), int)
            or isinstance(receipt.get("block_index"), bool)
            or receipt["block_index"] < 0
            or not isinstance(receipt.get("feed_length"), int)
            or isinstance(receipt.get("feed_length"), bool)
            or receipt["feed_length"] <= receipt["block_index"]
        ):
            raise StorageError("acknowledgement feed position is invalid")
        receipt_json = canonical_json(receipt)
        receipt_digest = _sha256(receipt_json)
        connection = self.connect("public")
        try:
            connection.execute("BEGIN IMMEDIATE")
            intent = connection.execute(
                "SELECT * FROM publication_outbox WHERE event_id = ?", (event_id,)
            ).fetchone()
            if intent is None:
                raise StorageError("publication intent does not exist")
            if receipt.get("digest") != intent["event_digest"]:
                self._quarantine_ack(
                    connection, event_id, "acknowledgement_digest_mismatch", receipt_json
                )
                connection.commit()
                raise StorageError("acknowledgement digest mismatch")
            existing = connection.execute(
                "SELECT * FROM publication_acknowledgements WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if existing is not None:
                if existing["receipt_digest"] != receipt_digest:
                    self._quarantine_ack(
                        connection,
                        event_id,
                        "acknowledgement_conflict",
                        receipt_json,
                    )
                    connection.commit()
                    raise StorageError("conflicting acknowledgement quarantined")
                connection.commit()
                return self._publication_row(connection, event_id)
            connection.execute(
                """
                INSERT INTO publication_acknowledgements(
                    acknowledgement_id, intent_id, event_id, event_digest,
                    feed_key, block_index, feed_length, receipt_digest,
                    receipt_json, acknowledged_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "urn:hapa:language:ack:" + str(uuid.uuid4()),
                    intent["intent_id"],
                    event_id,
                    intent["event_digest"],
                    receipt["feed_key"],
                    receipt["block_index"],
                    receipt["feed_length"],
                    receipt_digest,
                    receipt_json,
                    utc_now(),
                ),
            )
            connection.commit()
            return self._publication_row(connection, event_id)
        except StorageError:
            if connection.in_transaction:
                connection.rollback()
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _quarantine_ack(
        connection: sqlite3.Connection, event_id: str, reason: str, receipt_json: str
    ) -> None:
        connection.execute(
            """
            INSERT INTO acknowledgement_quarantine(
                quarantine_id, event_id, reason, receipt_json, quarantined_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                "urn:hapa:language:ack-quarantine:" + str(uuid.uuid4()),
                event_id,
                reason,
                receipt_json,
                utc_now(),
            ),
        )

    def pending_publications(self) -> List[Dict[str, Any]]:
        connection = self.connect("public")
        try:
            rows = connection.execute(
                """
                SELECT o.* FROM publication_outbox o
                LEFT JOIN publication_acknowledgements a ON a.intent_id = o.intent_id
                WHERE a.acknowledgement_id IS NULL
                ORDER BY o.created_at, o.intent_id
                """
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def export_public_events(self, *, acknowledged_only: bool = True) -> List[Dict[str, Any]]:
        """Export only the public physical partition, acknowledged by default."""

        connection = self.connect("public")
        try:
            if acknowledged_only:
                rows = connection.execute(
                    """
                    SELECT e.envelope_json FROM events e
                    JOIN publication_acknowledgements a ON a.event_id = e.event_id
                    ORDER BY e.occurred_at, e.feed_id, e.feed_sequence, e.event_id
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT envelope_json FROM events
                    ORDER BY occurred_at, feed_id, feed_sequence, event_id
                    """
                ).fetchall()
            exported = [json.loads(row["envelope_json"]) for row in rows]
            for event in exported:
                violations = validate_partition_policy("public", event)
                if violations:
                    raise StorageError(
                        "stored public event fails export policy: " + ";".join(violations)
                    )
            return exported
        finally:
            connection.close()


# Compatibility with the architecture prose and likely application-core naming.
EventStore = Storage
