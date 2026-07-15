"""Isolated, deterministic storage for verified peer reconstruction snapshots.

The peer-snapshot cache is deliberately not an event ledger.  It lives below
``STATE_ROOT/peer-snapshots`` and has no code path to the private/public
databases, recommendations, or publication outbox.  Snapshot bytes are
canonical JSON addressed by SHA-256; mutable local workflow state is kept in a
separate owned SQLite database.

Snapshot and command contracts are closed v1 allowlists.  Wall clocks and
filesystem paths are absent from those contracts, so content identities are
stable across restart, peer arrival order, and machines.

Every snapshot read revalidates canonical bytes, content digests, and derived
analysis.  That byte-integrity check is deliberately weaker than local
``verified`` state: verification additionally requires verified custody and a
fully ready snapshot (no ancestry gap, required-media gap, or competing head).
"""

from __future__ import annotations

import contextlib
import copy
import errno
import fcntl
import json
import math
import os
import re
import sqlite3
import stat
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .events import canonical_json, sha256_hex


SNAPSHOT_SCHEMA = "hapa.language.peer-snapshot.v1"
COMMAND_SCHEMA = "hapa.language.peer-snapshot-command.v1"
APPLICATION_ID = 0x4850534E  # "HPSN"
STORAGE_SCHEMA_VERSION = 1
DATABASE_FILENAME = "peer-snapshots.sqlite3"
BUSY_TIMEOUT_MS = 5000

SNAPSHOT_FIELDS = frozenset(
    {
        "schema_version",
        "replica_id",
        "replica_version",
        "source_peer_id",
        "objects",
        "heads",
        "ancestry",
        "media",
        "custody",
    }
)
OBJECT_FIELDS = frozenset({"kind", "digest", "body"})
ANCESTRY_FIELDS = frozenset({"child_digest", "parent_digest"})
MEDIA_FIELDS = frozenset({"content_digest", "required", "availability"})
CUSTODY_FIELDS = frozenset(
    {
        "transport",
        "feed_key",
        "feed_length",
        "receipt_digests",
        "verification_status",
    }
)

OBJECT_KINDS = frozenset(
    {
        "card_bundle",
        "conflict_projection",
        "lineage_receipt",
        "media_manifest",
        "public_event",
        "registry_entry",
    }
)
TRANSPORTS = frozenset({"archive", "direct", "hypercore"})
VERIFICATION_STATES = frozenset({"quarantined", "unverified", "verified"})
MEDIA_AVAILABILITY = frozenset({"available", "missing", "not_required"})
OPERATIONS = frozenset({"verify", "materialize", "retry", "rebase", "discard"})

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REASON = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_STAGE_NAME = re.compile(r"^stage-[0-9a-f]{32}(?:\.tmp(?:-journal)?)?$")
_OBJECT_DIRECTORY = re.compile(r"^[0-9a-f]{2}$")
_OBJECT_FILENAME = re.compile(r"^[0-9a-f]{64}\.json$")
_FORBIDDEN_LOCAL_KEYS = frozenset(
    {
        "absolute_path",
        "cache_path",
        "cached_at",
        "downloaded_at",
        "file_path",
        "filesystem_path",
        "local_path",
        "local_paths",
        "local_updated_at",
        "observed_at",
        "received_at",
        "state_root",
    }
)


class PeerSnapshotError(RuntimeError):
    """An invalid contract, unsafe path, or corrupt cache was refused."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message)
        super().__init__(self.code + ((": " + self.message) if self.message else ""))


class PeerSnapshotConflict(PeerSnapshotError):
    """A compare-and-swap or idempotency precondition did not hold."""


def _fail(code: str, message: str = "") -> None:
    raise PeerSnapshotError(code, message)


def _conflict(code: str, message: str = "") -> None:
    raise PeerSnapshotConflict(code, message)


def _exact(value: Any, fields: Set[str] | frozenset[str], path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("contract_type", path + " must be an object")
    keys = set(value.keys())
    if not all(isinstance(key, str) for key in value.keys()):
        _fail("contract_key", path + " keys must be strings")
    if keys != set(fields):
        missing = sorted(set(fields) - keys)
        unknown = sorted(keys - set(fields))
        _fail(
            "contract_fields",
            "%s missing=%s unknown=%s" % (path, ",".join(missing), ",".join(unknown)),
        )
    return value


def _identifier(value: Any, path: str, *, maximum: int = 512) -> str:
    if not isinstance(value, str):
        _fail("contract_type", path + " must be a string")
    normalized = unicodedata.normalize("NFC", value)
    if not normalized or len(normalized) > maximum:
        _fail("contract_identifier", path + " has an invalid length")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        _fail("contract_identifier", path + " contains a control character")
    return normalized


def _digest(value: Any, path: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        _fail("contract_digest", path + " must be a lowercase SHA-256 digest")
    return value


def _integer(value: Any, path: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        _fail("contract_integer", "%s must be an integer >= %d" % (path, minimum))
    return value


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail("contract_boolean", path + " must be a boolean")
    return value


def _json_value(value: Any, path: str = "$.body", *, depth: int = 0) -> Any:
    """Copy a finite JSON value while refusing machine-local metadata."""

    if depth > 64:
        _fail("contract_depth", path + " exceeds the maximum nesting depth")
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _fail("contract_number", path + " must be finite")
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item, "%s[%d]" % (path, index), depth=depth + 1) for index, item in enumerate(value)]
    if isinstance(value, Mapping):
        normalized: Dict[str, Any] = {}
        for raw_key, item in value.items():
            if not isinstance(raw_key, str):
                _fail("contract_key", path + " keys must be strings")
            key = unicodedata.normalize("NFC", raw_key)
            if key in _FORBIDDEN_LOCAL_KEYS:
                _fail("local_metadata_forbidden", path + "." + key)
            if key in normalized:
                _fail("unicode_key_collision", path + "." + key)
            normalized[key] = _json_value(item, path + "." + key, depth=depth + 1)
        return normalized
    _fail("contract_json", path + " must contain only JSON values")
    raise AssertionError("unreachable")


def _normalized_set(values: Any, path: str) -> List[str]:
    if not isinstance(values, list):
        _fail("contract_type", path + " must be an array")
    normalized = sorted({_digest(value, "%s[%d]" % (path, index)) for index, value in enumerate(values)})
    if len(normalized) != len(values):
        _fail("contract_duplicate", path + " must be a set")
    return normalized


def _detect_cycle(edges: Sequence[Mapping[str, str]]) -> None:
    parents: Dict[str, List[str]] = {}
    for edge in edges:
        parents.setdefault(edge["child_digest"], []).append(edge["parent_digest"])
    visiting: Set[str] = set()
    visited: Set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            _fail("ancestry_cycle", "snapshot ancestry must be acyclic")
        if node in visited:
            return
        visiting.add(node)
        for parent in parents.get(node, ()):  # Missing parents are valid gaps.
            if parent in parents:
                visit(parent)
        visiting.remove(node)
        visited.add(node)

    for child in sorted(parents):
        visit(child)


def validate_snapshot(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    """Return the canonical v1 snapshot representation.

    Input arrays may arrive in any order.  The returned representation sorts
    set-like collections so its digest is permutation invariant.
    """

    item = _exact(snapshot, SNAPSHOT_FIELDS, "$")
    if item["schema_version"] != SNAPSHOT_SCHEMA:
        _fail("snapshot_schema", "unsupported snapshot schema")

    objects_raw = item["objects"]
    if not isinstance(objects_raw, list):
        _fail("contract_type", "$.objects must be an array")
    objects: List[Dict[str, Any]] = []
    seen_digests: Set[str] = set()
    for index, raw in enumerate(objects_raw):
        path = "$.objects[%d]" % index
        obj = _exact(raw, OBJECT_FIELDS, path)
        kind = obj["kind"]
        if kind not in OBJECT_KINDS:
            _fail("object_kind", path + ".kind is unsupported")
        body = _json_value(obj["body"], path + ".body")
        digest = _digest(obj["digest"], path + ".digest")
        if sha256_hex(canonical_json(body)) != digest:
            _fail("object_digest_mismatch", path + ".digest")
        if digest in seen_digests:
            _fail("object_digest_collision", path + ".digest")
        seen_digests.add(digest)
        objects.append({"kind": kind, "digest": digest, "body": body})
    objects.sort(key=lambda value: (value["kind"], value["digest"]))

    heads = _normalized_set(item["heads"], "$.heads")
    if any(head not in seen_digests for head in heads):
        _fail("head_missing", "every head must name a supplied object")

    ancestry_raw = item["ancestry"]
    if not isinstance(ancestry_raw, list):
        _fail("contract_type", "$.ancestry must be an array")
    ancestry: List[Dict[str, str]] = []
    seen_edges: Set[Tuple[str, str]] = set()
    for index, raw in enumerate(ancestry_raw):
        path = "$.ancestry[%d]" % index
        edge = _exact(raw, ANCESTRY_FIELDS, path)
        child = _digest(edge["child_digest"], path + ".child_digest")
        parent = _digest(edge["parent_digest"], path + ".parent_digest")
        if child == parent:
            _fail("ancestry_cycle", path + " cannot be self-referential")
        if child not in seen_digests:
            _fail("ancestry_child_missing", path + ".child_digest")
        pair = (child, parent)
        if pair in seen_edges:
            _fail("contract_duplicate", path + " duplicates an ancestry edge")
        seen_edges.add(pair)
        ancestry.append({"child_digest": child, "parent_digest": parent})
    ancestry.sort(key=lambda value: (value["child_digest"], value["parent_digest"]))
    _detect_cycle(ancestry)

    media_raw = item["media"]
    if not isinstance(media_raw, list):
        _fail("contract_type", "$.media must be an array")
    media: List[Dict[str, Any]] = []
    seen_media: Set[str] = set()
    for index, raw in enumerate(media_raw):
        path = "$.media[%d]" % index
        entry = _exact(raw, MEDIA_FIELDS, path)
        content_digest = _digest(entry["content_digest"], path + ".content_digest")
        required = _boolean(entry["required"], path + ".required")
        availability = entry["availability"]
        if availability not in MEDIA_AVAILABILITY:
            _fail("media_availability", path + ".availability is unsupported")
        if required and availability == "not_required":
            _fail("media_availability", path + " contradicts required=true")
        if not required and availability == "missing":
            _fail("media_availability", path + " must use not_required when optional")
        if content_digest in seen_media:
            _fail("contract_duplicate", path + ".content_digest")
        seen_media.add(content_digest)
        media.append(
            {
                "content_digest": content_digest,
                "required": required,
                "availability": availability,
            }
        )
    media.sort(key=lambda value: value["content_digest"])

    custody_raw = _exact(item["custody"], CUSTODY_FIELDS, "$.custody")
    transport = custody_raw["transport"]
    verification_status = custody_raw["verification_status"]
    if transport not in TRANSPORTS:
        _fail("custody_transport", "$.custody.transport is unsupported")
    if verification_status not in VERIFICATION_STATES:
        _fail("custody_verification", "$.custody.verification_status is unsupported")
    custody = {
        "transport": transport,
        "feed_key": _identifier(custody_raw["feed_key"], "$.custody.feed_key"),
        "feed_length": _integer(custody_raw["feed_length"], "$.custody.feed_length"),
        "receipt_digests": _normalized_set(custody_raw["receipt_digests"], "$.custody.receipt_digests"),
        "verification_status": verification_status,
    }

    return {
        "schema_version": SNAPSHOT_SCHEMA,
        "replica_id": _identifier(item["replica_id"], "$.replica_id"),
        "replica_version": _integer(item["replica_version"], "$.replica_version", minimum=1),
        "source_peer_id": _identifier(item["source_peer_id"], "$.source_peer_id"),
        "objects": objects,
        "heads": heads,
        "ancestry": ancestry,
        "media": media,
        "custody": custody,
    }


def snapshot_digest(snapshot: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(validate_snapshot(snapshot)))


def snapshot_analysis(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    normalized = validate_snapshot(snapshot)
    supplied = {item["digest"] for item in normalized["objects"]}
    gaps = sorted(
        {
            edge["parent_digest"]
            for edge in normalized["ancestry"]
            if edge["parent_digest"] not in supplied
        }
    )
    missing_media = sorted(
        entry["content_digest"]
        for entry in normalized["media"]
        if entry["required"] and entry["availability"] == "missing"
    )
    competing_heads = len(normalized["heads"]) > 1
    if normalized["custody"]["verification_status"] == "quarantined":
        status = "quarantined"
    elif gaps or missing_media:
        status = "partial"
    elif competing_heads:
        status = "conflict"
    elif normalized["custody"]["verification_status"] != "verified":
        status = "unverified"
    else:
        status = "ready"
    analysis: Dict[str, Any] = {
        "status": status,
        "gap_digests": gaps,
        "missing_media_digests": missing_media,
        "head_digests": list(normalized["heads"]),
        "competing_heads": competing_heads,
        "custody_verification": normalized["custody"]["verification_status"],
    }
    analysis["analysis_digest"] = sha256_hex(canonical_json(analysis))
    return analysis


SCHEMA = """
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY
);

CREATE TABLE content_objects (
    digest TEXT NOT NULL,
    object_kind TEXT NOT NULL,
    byte_length INTEGER NOT NULL CHECK (byte_length >= 0),
    PRIMARY KEY (digest, object_kind)
);

CREATE TABLE snapshots (
    snapshot_digest TEXT PRIMARY KEY,
    replica_id TEXT NOT NULL,
    replica_version INTEGER NOT NULL CHECK (replica_version >= 1),
    source_peer_id TEXT NOT NULL,
    snapshot_bytes INTEGER NOT NULL CHECK (snapshot_bytes > 0),
    analysis_json TEXT NOT NULL,
    UNIQUE (replica_id, replica_version)
);

CREATE TABLE replicas (
    replica_id TEXT PRIMARY KEY,
    replica_version INTEGER NOT NULL CHECK (replica_version >= 1),
    snapshot_digest TEXT NOT NULL REFERENCES snapshots(snapshot_digest)
);

CREATE TABLE snapshot_state (
    snapshot_digest TEXT PRIMARY KEY REFERENCES snapshots(snapshot_digest),
    verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1)),
    materialized INTEGER NOT NULL DEFAULT 0 CHECK (materialized IN (0, 1)),
    discarded INTEGER NOT NULL DEFAULT 0 CHECK (discarded IN (0, 1)),
    rebase_target_digest TEXT REFERENCES snapshots(snapshot_digest)
);

CREATE TABLE commands (
    idempotency_key TEXT PRIMARY KEY,
    command_digest TEXT NOT NULL,
    command_json TEXT NOT NULL,
    operation_id TEXT NOT NULL UNIQUE,
    result_json TEXT NOT NULL
);

CREATE TABLE operations (
    operation_id TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    replica_id TEXT NOT NULL,
    snapshot_digest TEXT,
    target_snapshot_digest TEXT,
    command_digest TEXT NOT NULL UNIQUE,
    result_json TEXT NOT NULL
);

CREATE TABLE quarantine (
    fingerprint TEXT PRIMARY KEY,
    candidate_digest TEXT NOT NULL,
    reason TEXT NOT NULL,
    errors_json TEXT NOT NULL
);

CREATE TRIGGER content_objects_no_update BEFORE UPDATE ON content_objects
BEGIN SELECT RAISE(ABORT, 'content objects are immutable'); END;
CREATE TRIGGER content_objects_no_delete BEFORE DELETE ON content_objects
BEGIN SELECT RAISE(ABORT, 'content objects are immutable'); END;
CREATE TRIGGER snapshots_no_update BEFORE UPDATE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots are immutable'); END;
CREATE TRIGGER snapshots_no_delete BEFORE DELETE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots are immutable'); END;
CREATE TRIGGER commands_no_update BEFORE UPDATE ON commands
BEGIN SELECT RAISE(ABORT, 'commands are immutable'); END;
CREATE TRIGGER commands_no_delete BEFORE DELETE ON commands
BEGIN SELECT RAISE(ABORT, 'commands are immutable'); END;
CREATE TRIGGER operations_no_update BEFORE UPDATE ON operations
BEGIN SELECT RAISE(ABORT, 'operations are immutable'); END;
CREATE TRIGGER operations_no_delete BEFORE DELETE ON operations
BEGIN SELECT RAISE(ABORT, 'operations are immutable'); END;
CREATE TRIGGER quarantine_no_update BEFORE UPDATE ON quarantine
BEGIN SELECT RAISE(ABORT, 'quarantine is immutable'); END;
CREATE TRIGGER quarantine_no_delete BEFORE DELETE ON quarantine
BEGIN SELECT RAISE(ABORT, 'quarantine is immutable'); END;
"""

_REQUIRED_TABLES = frozenset(
    {
        "schema_migrations",
        "content_objects",
        "snapshots",
        "replicas",
        "snapshot_state",
        "commands",
        "operations",
        "quarantine",
    }
)
_REQUIRED_TRIGGERS = frozenset(
    {
        "content_objects_no_update",
        "content_objects_no_delete",
        "snapshots_no_update",
        "snapshots_no_delete",
        "commands_no_update",
        "commands_no_delete",
        "operations_no_update",
        "operations_no_delete",
        "quarantine_no_update",
        "quarantine_no_delete",
    }
)


class PeerSnapshotStore:
    """Owned peer cache with content-addressed immutable snapshot bytes."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        busy_timeout_ms: int = BUSY_TIMEOUT_MS,
    ) -> None:
        self.state_root = Path(state_root)
        self.busy_timeout_ms = int(busy_timeout_ms)
        if self.busy_timeout_ms < 1:
            raise ValueError("busy_timeout_ms must be positive")
        self._assert_existing_directory(self.state_root, "state_root")
        self.root = self.state_root / "peer-snapshots"
        self.database_path = self.root / DATABASE_FILENAME
        self.objects_root = self.root / "objects"
        self.staging_root = self.root / "staging"
        self.lock_path = self.root / ".lock"

        if self.root.exists() or self.root.is_symlink():
            self._assert_existing_directory(self.root, "peer_snapshot_root")
            self._validate_known_paths_before_open()
            if self.database_path.exists() or self.database_path.is_symlink():
                self._preflight_database()
        else:
            self.root.mkdir(mode=0o700)
            self._fsync_directory(self.state_root)

        self._ensure_directory(self.staging_root)
        with self._exclusive_lock():
            if self.database_path.exists() or self.database_path.is_symlink():
                self._preflight_database()
            else:
                self._initialize_database_locked()
            self._ensure_directory(self.objects_root)
            self._cleanup_staging_locked()
            self._reconcile_locked()

    @staticmethod
    def _assert_existing_directory(path: Path, label: str) -> None:
        try:
            details = path.lstat()
        except FileNotFoundError:
            _fail("unsafe_path", label + " must already exist")
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            _fail("unsafe_path", label + " must be a real directory")

    @staticmethod
    def _assert_regular(path: Path, label: str) -> os.stat_result:
        try:
            details = path.lstat()
        except FileNotFoundError:
            _fail("missing_path", label + " is missing")
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
            _fail("unsafe_path", label + " must be a regular file")
        if details.st_nlink != 1:
            _fail("unsafe_path", label + " must not be hard-linked")
        return details

    def _ensure_directory(self, path: Path) -> None:
        if path.exists() or path.is_symlink():
            self._assert_existing_directory(path, path.name)
            return
        path.mkdir(mode=0o700)
        self._fsync_directory(path.parent)

    def _validate_known_paths_before_open(self) -> None:
        for path in (self.staging_root, self.objects_root):
            if path.exists() or path.is_symlink():
                self._assert_existing_directory(path, path.name)
        if self.database_path.exists() or self.database_path.is_symlink():
            self._assert_regular(self.database_path, "peer_snapshot_database")
        if self.lock_path.exists() or self.lock_path.is_symlink():
            self._assert_regular(self.lock_path, "peer_snapshot_lock")

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @contextlib.contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(str(self.lock_path), flags, 0o600)
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                _fail("unsafe_path", "peer_snapshot_lock must be a unique regular file")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _read_only_connection(self) -> sqlite3.Connection:
        self._assert_regular(self.database_path, "peer_snapshot_database")
        uri = self.database_path.absolute().as_uri() + "?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=self.busy_timeout_ms / 1000.0)

    def _preflight_database(self) -> None:
        try:
            connection = self._read_only_connection()
            try:
                application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
                user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if application_id != APPLICATION_ID:
                    _fail("database_application_id_mismatch", "peer snapshot database is not owned by this runtime")
                if user_version > STORAGE_SCHEMA_VERSION:
                    _fail("database_schema_newer_than_runtime", "peer snapshot database requires a newer runtime")
                if user_version != STORAGE_SCHEMA_VERSION:
                    _fail("database_schema_unsupported", "peer snapshot database schema is not v1")
                quick = connection.execute("PRAGMA quick_check").fetchone()
                if quick is None or quick[0] != "ok":
                    _fail("database_corrupt", "peer snapshot database failed quick_check")
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    _fail("database_corrupt", "peer snapshot database failed foreign_key_check")
                objects = connection.execute(
                    "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'trigger')"
                ).fetchall()
                tables = {name for kind, name in objects if kind == "table" and not name.startswith("sqlite_")}
                triggers = {name for kind, name in objects if kind == "trigger"}
                if tables != set(_REQUIRED_TABLES) or not set(_REQUIRED_TRIGGERS).issubset(triggers):
                    _fail("database_schema_corrupt", "peer snapshot database objects do not match v1")
                migrations = [row[0] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
                if migrations != [STORAGE_SCHEMA_VERSION]:
                    _fail("database_schema_corrupt", "peer snapshot migration history is invalid")
            finally:
                connection.close()
        except PeerSnapshotError:
            raise
        except (sqlite3.DatabaseError, OSError, ValueError) as exc:
            raise PeerSnapshotError("database_corrupt", exc.__class__.__name__) from None

    def _initialize_database_locked(self) -> None:
        self._cleanup_staging_locked()
        stage = self.staging_root / ("stage-" + uuid.uuid4().hex + ".tmp")
        connection: Optional[sqlite3.Connection] = None
        try:
            connection = sqlite3.connect(str(stage), isolation_level=None)
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("BEGIN IMMEDIATE")
            connection.executescript(SCHEMA)
            connection.execute("INSERT INTO schema_migrations(version) VALUES (?)", (STORAGE_SCHEMA_VERSION,))
            connection.execute("PRAGMA application_id = %d" % APPLICATION_ID)
            connection.execute("PRAGMA user_version = %d" % STORAGE_SCHEMA_VERSION)
            connection.commit()
            connection.close()
            connection = None
            os.chmod(stage, 0o600)
            descriptor = os.open(str(stage), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(str(stage), str(self.database_path))
            self._fsync_directory(self.root)
        except Exception as exc:
            if connection is not None:
                connection.close()
            try:
                if stage.exists():
                    stage.unlink()
            except OSError:
                pass
            if isinstance(exc, PeerSnapshotError):
                raise
            raise PeerSnapshotError("database_initialization_failed", exc.__class__.__name__) from None
        self._preflight_database()

    def _connection(self) -> sqlite3.Connection:
        self._preflight_database()
        connection = sqlite3.connect(
            str(self.database_path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _cleanup_staging_locked(self) -> None:
        self._ensure_directory(self.staging_root)
        for path in sorted(self.staging_root.iterdir(), key=lambda value: value.name):
            details = path.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                _fail("unsafe_staging_entry", "staging contains a non-regular entry")
            if _STAGE_NAME.fullmatch(path.name) is None:
                _fail("unexpected_staging_entry", "staging contains an unknown file")
            path.unlink()
        self._fsync_directory(self.staging_root)

    def _object_path(self, digest: str) -> Path:
        normalized = _digest(digest, "$.digest")
        directory = self.objects_root / normalized[:2]
        path = directory / (normalized + ".json")
        try:
            path.relative_to(self.objects_root)
        except ValueError:
            _fail("path_escape", "object path escaped peer snapshot storage")
        return path

    def _read_regular_bytes(self, path: Path, label: str) -> bytes:
        self._assert_regular(path, label)
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(str(path), flags)
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                _fail("unsafe_path", label + " changed while opening")
            chunks: List[bytes] = []
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(descriptor)

    def _write_object_locked(self, digest: str, payload: bytes) -> Tuple[Path, bool]:
        if sha256_hex(payload) != digest:
            _fail("object_digest_mismatch", "object bytes do not match their address")
        path = self._object_path(digest)
        directory = path.parent
        self._ensure_directory(self.objects_root)
        self._ensure_directory(directory)
        if path.exists() or path.is_symlink():
            current = self._read_regular_bytes(path, "content_object")
            if current != payload:
                _fail("immutable_object_collision", "existing object bytes differ from their digest")
            return path, False

        stage = self.staging_root / ("stage-" + uuid.uuid4().hex + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(str(stage), flags, 0o600)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            if path.exists() or path.is_symlink():
                current = self._read_regular_bytes(path, "content_object")
                if current != payload:
                    _fail("immutable_object_collision", "concurrent object bytes differ")
                stage.unlink()
                return path, False
            os.replace(str(stage), str(path))
            self._fsync_directory(directory)
            return path, True
        except Exception:
            try:
                if stage.exists():
                    stage.unlink()
            except OSError:
                pass
            raise

    def _read_object(self, digest: str) -> bytes:
        payload = self._read_regular_bytes(self._object_path(digest), "content_object")
        if sha256_hex(payload) != digest:
            _fail("content_object_corrupt", "stored object digest does not match its address")
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _fail("content_object_corrupt", "stored object is not canonical JSON")
        if canonical_json(decoded).encode("utf-8") != payload:
            _fail("content_object_corrupt", "stored object bytes are not canonical JSON")
        return payload

    def _reconcile_locked(self) -> None:
        self._ensure_directory(self.objects_root)
        connection = self._connection()
        try:
            object_rows = connection.execute(
                "SELECT digest, object_kind, byte_length FROM content_objects ORDER BY digest, object_kind"
            ).fetchall()
            snapshot_rows = connection.execute(
                "SELECT snapshot_digest, replica_id, replica_version, source_peer_id, snapshot_bytes, analysis_json "
                "FROM snapshots ORDER BY replica_id, replica_version"
            ).fetchall()
            replica_rows = connection.execute(
                "SELECT replica_id, replica_version, snapshot_digest FROM replicas ORDER BY replica_id"
            ).fetchall()
        finally:
            connection.close()

        referenced: Set[str] = set()
        expected_lengths: Dict[str, int] = {}
        object_kinds: Set[Tuple[str, str]] = set()
        for row in object_rows:
            digest = row["digest"]
            kind = row["object_kind"]
            byte_length = row["byte_length"]
            if (
                not isinstance(digest, str)
                or _DIGEST.fullmatch(digest) is None
                or kind not in (set(OBJECT_KINDS) | {"peer_snapshot"})
                or isinstance(byte_length, bool)
                or not isinstance(byte_length, int)
                or byte_length < 0
            ):
                _fail("database_corrupt", "content object metadata is invalid")
            if digest in expected_lengths and expected_lengths[digest] != byte_length:
                _fail("database_corrupt", "one object address has inconsistent lengths")
            expected_lengths[digest] = byte_length
            referenced.add(digest)
            object_kinds.add((digest, kind))

        found: Set[str] = set()
        for directory in sorted(self.objects_root.iterdir(), key=lambda value: value.name):
            details = directory.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode) or _OBJECT_DIRECTORY.fullmatch(directory.name) is None:
                _fail("unsafe_object_entry", "objects contains an invalid directory")
            for path in sorted(directory.iterdir(), key=lambda value: value.name):
                details = path.lstat()
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    _fail("unsafe_object_entry", "objects contains a non-regular file")
                if _OBJECT_FILENAME.fullmatch(path.name) is None or path.name[:2] != directory.name:
                    _fail("unsafe_object_entry", "objects contains a malformed address")
                digest = path.name[:-5]
                if digest not in referenced:
                    path.unlink()
                    continue
                payload = self._read_object(digest)
                if len(payload) != expected_lengths[digest]:
                    _fail("database_corrupt", "content object length metadata is invalid")
                found.add(digest)
        missing = sorted(referenced - found)
        if missing:
            _fail("content_object_missing", "database references a missing object")

        snapshots_by_replica: Dict[str, List[Tuple[int, str]]] = {}
        for row in snapshot_rows:
            digest = row["snapshot_digest"]
            if (digest, "peer_snapshot") not in object_kinds:
                _fail("database_corrupt", "snapshot has no owned content-object record")
            payload = self._read_object(digest)
            try:
                decoded = json.loads(payload.decode("utf-8"))
                normalized = validate_snapshot(decoded)
                analysis = snapshot_analysis(normalized)
                stored_analysis = json.loads(row["analysis_json"])
            except (PeerSnapshotError, UnicodeDecodeError, json.JSONDecodeError):
                _fail("database_corrupt", "snapshot metadata cannot be re-derived")
            if (
                canonical_json(normalized).encode("utf-8") != payload
                or row["snapshot_bytes"] != len(payload)
                or row["replica_id"] != normalized["replica_id"]
                or row["replica_version"] != normalized["replica_version"]
                or row["source_peer_id"] != normalized["source_peer_id"]
                or canonical_json(stored_analysis) != row["analysis_json"]
                or stored_analysis != analysis
            ):
                _fail("database_corrupt", "snapshot metadata differs from immutable bytes")
            for obj in normalized["objects"]:
                if (obj["digest"], obj["kind"]) not in object_kinds:
                    _fail("database_corrupt", "snapshot component has no owned object record")
            snapshots_by_replica.setdefault(normalized["replica_id"], []).append(
                (normalized["replica_version"], digest)
            )

        current = {
            row["replica_id"]: (row["replica_version"], row["snapshot_digest"])
            for row in replica_rows
        }
        expected_current = {
            replica_id: max(versions)
            for replica_id, versions in snapshots_by_replica.items()
        }
        if current != expected_current:
            _fail("database_corrupt", "replica heads do not name the latest stored versions")

    @staticmethod
    def _command_digest(command: Mapping[str, Any]) -> str:
        return sha256_hex(canonical_json(command))

    @staticmethod
    def _operation_id(command_digest: str) -> str:
        return "urn:hapa:language:peer-operation:" + command_digest

    def _normalize_command(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(command, Mapping):
            _fail("contract_type", "command must be an object")
        operation = command.get("operation")
        if operation not in OPERATIONS:
            _fail("command_operation", "unsupported peer snapshot operation")
        fields = {
            "schema_version",
            "operation",
            "idempotency_key",
            "replica_id",
            "expected_replica_version",
        }
        if operation in {"verify", "materialize", "discard"}:
            fields.add("snapshot_digest")
        elif operation == "rebase":
            fields.update({"snapshot_digest", "target_snapshot_digest"})
        else:
            fields.add("prior_operation_id")
        item = _exact(command, frozenset(fields), "$")
        if item["schema_version"] != COMMAND_SCHEMA:
            _fail("command_schema", "unsupported command schema")
        key = _identifier(item["idempotency_key"], "$.idempotency_key", maximum=128)
        normalized: Dict[str, Any] = {
            "schema_version": COMMAND_SCHEMA,
            "operation": operation,
            "idempotency_key": key,
            "replica_id": _identifier(item["replica_id"], "$.replica_id"),
            "expected_replica_version": _integer(
                item["expected_replica_version"], "$.expected_replica_version"
            ),
        }
        if "snapshot_digest" in fields:
            normalized["snapshot_digest"] = _digest(item["snapshot_digest"], "$.snapshot_digest")
        if operation == "rebase":
            normalized["target_snapshot_digest"] = _digest(
                item["target_snapshot_digest"], "$.target_snapshot_digest"
            )
        if operation == "retry":
            prior = _identifier(item["prior_operation_id"], "$.prior_operation_id")
            if not prior.startswith("urn:hapa:language:peer-operation:"):
                _fail("prior_operation_id", "retry requires a peer operation ID")
            normalized["prior_operation_id"] = prior
        return normalized

    @staticmethod
    def _check_replica_version(
        connection: sqlite3.Connection, replica_id: str, expected: int
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT replica_version, snapshot_digest FROM replicas WHERE replica_id = ?",
            (replica_id,),
        ).fetchone()
        actual = int(row["replica_version"]) if row is not None else 0
        if actual != expected:
            _conflict(
                "replica_version_conflict",
                "expected=%d actual=%d" % (expected, actual),
            )
        return row

    @staticmethod
    def _idempotent_replay(
        connection: sqlite3.Connection, idempotency_key: str, command_digest: str
    ) -> Optional[Dict[str, Any]]:
        row = connection.execute(
            "SELECT command_digest, result_json FROM commands WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        if row["command_digest"] != command_digest:
            _conflict("idempotency_conflict", "the key was used for a different command")
        result = json.loads(row["result_json"])
        result["idempotent"] = True
        return result

    def store_snapshot(
        self,
        snapshot: Mapping[str, Any],
        *,
        idempotency_key: str,
        expected_replica_version: int,
    ) -> Dict[str, Any]:
        normalized = validate_snapshot(snapshot)
        expected = _integer(expected_replica_version, "$.expected_replica_version")
        if normalized["replica_version"] != expected + 1:
            _conflict(
                "replica_version_conflict",
                "snapshot replica_version must equal expected + 1",
            )
        key = _identifier(idempotency_key, "$.idempotency_key", maximum=128)
        snapshot_bytes = canonical_json(normalized).encode("utf-8")
        digest = sha256_hex(snapshot_bytes)
        command = {
            "schema_version": COMMAND_SCHEMA,
            "operation": "store",
            "idempotency_key": key,
            "replica_id": normalized["replica_id"],
            "expected_replica_version": expected,
            "snapshot_digest": digest,
        }
        command_digest = self._command_digest(command)
        operation_id = self._operation_id(command_digest)
        created_paths: List[Path] = []

        with self._exclusive_lock():
            connection = self._connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                replay = self._idempotent_replay(connection, key, command_digest)
                if replay is not None:
                    connection.rollback()
                    return replay
                self._check_replica_version(connection, normalized["replica_id"], expected)

                for obj in normalized["objects"]:
                    payload = canonical_json(obj["body"]).encode("utf-8")
                    path, created = self._write_object_locked(obj["digest"], payload)
                    if created:
                        created_paths.append(path)
                    connection.execute(
                        "INSERT OR IGNORE INTO content_objects(digest, object_kind, byte_length) VALUES (?, ?, ?)",
                        (obj["digest"], obj["kind"], len(payload)),
                    )
                snapshot_path, snapshot_created = self._write_object_locked(digest, snapshot_bytes)
                if snapshot_created:
                    created_paths.append(snapshot_path)
                connection.execute(
                    "INSERT OR IGNORE INTO content_objects(digest, object_kind, byte_length) VALUES (?, 'peer_snapshot', ?)",
                    (digest, len(snapshot_bytes)),
                )
                analysis = snapshot_analysis(normalized)
                connection.execute(
                    "INSERT INTO snapshots(snapshot_digest, replica_id, replica_version, source_peer_id, snapshot_bytes, analysis_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        digest,
                        normalized["replica_id"],
                        normalized["replica_version"],
                        normalized["source_peer_id"],
                        len(snapshot_bytes),
                        canonical_json(analysis),
                    ),
                )
                connection.execute(
                    "INSERT INTO snapshot_state(snapshot_digest) VALUES (?)",
                    (digest,),
                )
                if expected == 0:
                    connection.execute(
                        "INSERT INTO replicas(replica_id, replica_version, snapshot_digest) VALUES (?, ?, ?)",
                        (normalized["replica_id"], normalized["replica_version"], digest),
                    )
                else:
                    changed = connection.execute(
                        "UPDATE replicas SET replica_version = ?, snapshot_digest = ? WHERE replica_id = ? AND replica_version = ?",
                        (normalized["replica_version"], digest, normalized["replica_id"], expected),
                    ).rowcount
                    if changed != 1:
                        _conflict("replica_version_conflict", "compare-and-swap lost")

                result: Dict[str, Any] = {
                    "operation_id": operation_id,
                    "operation": "store",
                    "replica_id": normalized["replica_id"],
                    "replica_version": normalized["replica_version"],
                    "snapshot_digest": digest,
                    "analysis": analysis,
                    "idempotent": False,
                }
                result_json = canonical_json(result)
                connection.execute(
                    "INSERT INTO operations(operation_id, operation, replica_id, snapshot_digest, target_snapshot_digest, command_digest, result_json) VALUES (?, 'store', ?, ?, NULL, ?, ?)",
                    (operation_id, normalized["replica_id"], digest, command_digest, result_json),
                )
                connection.execute(
                    "INSERT INTO commands(idempotency_key, command_digest, command_json, operation_id, result_json) VALUES (?, ?, ?, ?, ?)",
                    (key, command_digest, canonical_json(command), operation_id, result_json),
                )
                connection.commit()
                return copy.deepcopy(result)
            except Exception:
                connection.rollback()
                for path in reversed(created_paths):
                    try:
                        path.unlink()
                        self._fsync_directory(path.parent)
                    except FileNotFoundError:
                        pass
                raise
            finally:
                connection.close()

    def get_snapshot(self, digest: str) -> Dict[str, Any]:
        normalized_digest = _digest(digest, "$.snapshot_digest")
        connection = self._connection()
        try:
            row = connection.execute(
                "SELECT analysis_json FROM snapshots WHERE snapshot_digest = ?", (normalized_digest,)
            ).fetchone()
            if row is None:
                _fail("snapshot_not_found", "snapshot digest is unknown")
            state = connection.execute(
                "SELECT verified, materialized, discarded, rebase_target_digest FROM snapshot_state WHERE snapshot_digest = ?",
                (normalized_digest,),
            ).fetchone()
        finally:
            connection.close()
        payload = self._read_object(normalized_digest)
        snapshot = validate_snapshot(json.loads(payload.decode("utf-8")))
        if canonical_json(snapshot).encode("utf-8") != payload:
            _fail("content_object_corrupt", "snapshot normalization changed stored bytes")
        return {
            "snapshot_digest": normalized_digest,
            "snapshot": snapshot,
            "analysis": json.loads(row["analysis_json"]),
            "state": {
                "verified": bool(state["verified"]),
                "materialized": bool(state["materialized"]),
                "discarded": bool(state["discarded"]),
                "rebase_target_digest": state["rebase_target_digest"],
            },
        }

    def list_snapshots(
        self, *, replica_id: Optional[str] = None, include_discarded: bool = False
    ) -> List[Dict[str, Any]]:
        arguments: List[Any] = []
        where: List[str] = []
        if replica_id is not None:
            where.append("s.replica_id = ?")
            arguments.append(_identifier(replica_id, "$.replica_id"))
        if not include_discarded:
            where.append("ss.discarded = 0")
        sql = (
            "SELECT s.snapshot_digest, s.replica_id, s.replica_version, s.source_peer_id, s.analysis_json, "
            "ss.verified, ss.materialized, ss.discarded, ss.rebase_target_digest "
            "FROM snapshots s JOIN snapshot_state ss ON ss.snapshot_digest = s.snapshot_digest"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY s.replica_id, s.replica_version, s.snapshot_digest"
        connection = self._connection()
        try:
            rows = connection.execute(sql, arguments).fetchall()
        finally:
            connection.close()
        return [
            {
                "snapshot_digest": row["snapshot_digest"],
                "replica_id": row["replica_id"],
                "replica_version": row["replica_version"],
                "source_peer_id": row["source_peer_id"],
                "analysis": json.loads(row["analysis_json"]),
                "state": {
                    "verified": bool(row["verified"]),
                    "materialized": bool(row["materialized"]),
                    "discarded": bool(row["discarded"]),
                    "rebase_target_digest": row["rebase_target_digest"],
                },
            }
            for row in rows
        ]

    def replicas(self) -> List[Dict[str, Any]]:
        connection = self._connection()
        try:
            rows = connection.execute(
                "SELECT replica_id, replica_version, snapshot_digest FROM replicas ORDER BY replica_id"
            ).fetchall()
        finally:
            connection.close()
        return [dict(row) for row in rows]

    def apply_command(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = self._normalize_command(command)
        operation = normalized["operation"]
        command_digest = self._command_digest(normalized)
        operation_id = self._operation_id(command_digest)
        key = normalized["idempotency_key"]

        with self._exclusive_lock():
            connection = self._connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                replay = self._idempotent_replay(connection, key, command_digest)
                if replay is not None:
                    connection.rollback()
                    return replay
                replica = self._check_replica_version(
                    connection,
                    normalized["replica_id"],
                    normalized["expected_replica_version"],
                )
                if replica is None:
                    _fail("replica_not_found", "replica has no snapshots")

                snapshot_digest_value: Optional[str] = normalized.get("snapshot_digest")
                target_digest: Optional[str] = normalized.get("target_snapshot_digest")
                analysis: Optional[Dict[str, Any]] = None

                if operation == "retry":
                    prior = connection.execute(
                        "SELECT replica_id, snapshot_digest, target_snapshot_digest FROM operations WHERE operation_id = ?",
                        (normalized["prior_operation_id"],),
                    ).fetchone()
                    if prior is None or prior["replica_id"] != normalized["replica_id"]:
                        _fail("operation_not_found", "retry target is unknown for this replica")
                    snapshot_digest_value = prior["snapshot_digest"]
                    target_digest = prior["target_snapshot_digest"]
                else:
                    snapshot_row = connection.execute(
                        "SELECT replica_id, analysis_json FROM snapshots WHERE snapshot_digest = ?",
                        (snapshot_digest_value,),
                    ).fetchone()
                    if snapshot_row is None or snapshot_row["replica_id"] != normalized["replica_id"]:
                        _fail("snapshot_not_found", "snapshot is unknown for this replica")
                    analysis = json.loads(snapshot_row["analysis_json"])
                    # Byte-level verification occurs inside the same CAS window;
                    # opening a second SQLite connection here could otherwise
                    # contend with this transaction's reserved lock.
                    payload = self._read_object(snapshot_digest_value)
                    loaded_snapshot = validate_snapshot(json.loads(payload.decode("utf-8")))
                    if (
                        canonical_json(loaded_snapshot).encode("utf-8") != payload
                        or snapshot_analysis(loaded_snapshot) != analysis
                    ):
                        _fail("snapshot_analysis_corrupt", "stored analysis does not match snapshot bytes")

                if operation == "verify":
                    if (
                        analysis is None
                        or analysis["status"] != "ready"
                        or analysis["custody_verification"] != "verified"
                    ):
                        _conflict(
                            "snapshot_not_verifiable",
                            "local verification requires ready content and verified custody",
                        )
                    changed = connection.execute(
                        "UPDATE snapshot_state SET verified = 1 WHERE snapshot_digest = ? AND discarded = 0",
                        (snapshot_digest_value,),
                    ).rowcount
                    if changed != 1:
                        _conflict("snapshot_discarded", "discarded snapshots cannot be verified")
                elif operation == "materialize":
                    state = connection.execute(
                        "SELECT verified, discarded FROM snapshot_state WHERE snapshot_digest = ?",
                        (snapshot_digest_value,),
                    ).fetchone()
                    if state is None or state["discarded"]:
                        _conflict("snapshot_discarded", "discarded snapshots cannot be materialized")
                    if (
                        not state["verified"]
                        or analysis is None
                        or analysis["status"] != "ready"
                        or analysis["custody_verification"] != "verified"
                    ):
                        _conflict(
                            "snapshot_not_verified",
                            "materialization requires an already verified ready snapshot",
                        )
                    connection.execute(
                        "UPDATE snapshot_state SET materialized = 1 WHERE snapshot_digest = ?",
                        (snapshot_digest_value,),
                    )
                elif operation == "discard":
                    connection.execute(
                        "UPDATE snapshot_state SET materialized = 0, discarded = 1 WHERE snapshot_digest = ?",
                        (snapshot_digest_value,),
                    )
                elif operation == "rebase":
                    if snapshot_digest_value == target_digest:
                        _fail("rebase_target", "source and target snapshots must differ")
                    target = connection.execute(
                        "SELECT s.replica_id, ss.discarded "
                        "FROM snapshots s "
                        "JOIN snapshot_state ss ON ss.snapshot_digest = s.snapshot_digest "
                        "WHERE s.snapshot_digest = ?",
                        (target_digest,),
                    ).fetchone()
                    if target is None or target["replica_id"] != normalized["replica_id"]:
                        _fail("snapshot_not_found", "rebase target is unknown for this replica")
                    if target["discarded"]:
                        _conflict(
                            "rebase_target_unavailable",
                            "the retained target was discarded",
                        )
                    changed = connection.execute(
                        "UPDATE snapshot_state SET rebase_target_digest = ? WHERE snapshot_digest = ? AND discarded = 0",
                        (target_digest, snapshot_digest_value),
                    ).rowcount
                    if changed != 1:
                        _conflict("snapshot_discarded", "discarded snapshots cannot be rebased")

                result: Dict[str, Any] = {
                    "operation_id": operation_id,
                    "operation": operation,
                    "replica_id": normalized["replica_id"],
                    "replica_version": normalized["expected_replica_version"],
                    "snapshot_digest": snapshot_digest_value,
                    "target_snapshot_digest": target_digest,
                    "idempotent": False,
                }
                if operation == "retry":
                    result["prior_operation_id"] = normalized["prior_operation_id"]
                if analysis is not None:
                    result["analysis"] = analysis
                result_json = canonical_json(result)
                connection.execute(
                    "INSERT INTO operations(operation_id, operation, replica_id, snapshot_digest, target_snapshot_digest, command_digest, result_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        operation_id,
                        operation,
                        normalized["replica_id"],
                        snapshot_digest_value,
                        target_digest,
                        command_digest,
                        result_json,
                    ),
                )
                connection.execute(
                    "INSERT INTO commands(idempotency_key, command_digest, command_json, operation_id, result_json) VALUES (?, ?, ?, ?, ?)",
                    (key, command_digest, canonical_json(normalized), operation_id, result_json),
                )
                connection.commit()
                return copy.deepcopy(result)
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def verify(
        self, replica_id: str, snapshot_digest: str, *, expected_replica_version: int, idempotency_key: str
    ) -> Dict[str, Any]:
        """Assert local trust only for ready bytes with verified peer custody."""

        return self.apply_command(
            {
                "schema_version": COMMAND_SCHEMA,
                "operation": "verify",
                "idempotency_key": idempotency_key,
                "replica_id": replica_id,
                "expected_replica_version": expected_replica_version,
                "snapshot_digest": snapshot_digest,
            }
        )

    def materialize(
        self, replica_id: str, snapshot_digest: str, *, expected_replica_version: int, idempotency_key: str
    ) -> Dict[str, Any]:
        """Mark an already locally verified, ready snapshot materialized."""

        return self.apply_command(
            {
                "schema_version": COMMAND_SCHEMA,
                "operation": "materialize",
                "idempotency_key": idempotency_key,
                "replica_id": replica_id,
                "expected_replica_version": expected_replica_version,
                "snapshot_digest": snapshot_digest,
            }
        )

    def discard(
        self, replica_id: str, snapshot_digest: str, *, expected_replica_version: int, idempotency_key: str
    ) -> Dict[str, Any]:
        return self.apply_command(
            {
                "schema_version": COMMAND_SCHEMA,
                "operation": "discard",
                "idempotency_key": idempotency_key,
                "replica_id": replica_id,
                "expected_replica_version": expected_replica_version,
                "snapshot_digest": snapshot_digest,
            }
        )

    def rebase(
        self,
        replica_id: str,
        snapshot_digest: str,
        target_snapshot_digest: str,
        *,
        expected_replica_version: int,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        return self.apply_command(
            {
                "schema_version": COMMAND_SCHEMA,
                "operation": "rebase",
                "idempotency_key": idempotency_key,
                "replica_id": replica_id,
                "expected_replica_version": expected_replica_version,
                "snapshot_digest": snapshot_digest,
                "target_snapshot_digest": target_snapshot_digest,
            }
        )

    def retry(
        self,
        replica_id: str,
        prior_operation_id: str,
        *,
        expected_replica_version: int,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        return self.apply_command(
            {
                "schema_version": COMMAND_SCHEMA,
                "operation": "retry",
                "idempotency_key": idempotency_key,
                "replica_id": replica_id,
                "expected_replica_version": expected_replica_version,
                "prior_operation_id": prior_operation_id,
            }
        )

    def quarantine(
        self, candidate: Any, *, reason: str, errors: Sequence[str] = ()
    ) -> Dict[str, Any]:
        if not isinstance(reason, str) or _SAFE_REASON.fullmatch(reason) is None:
            _fail("quarantine_reason", "reason must be a bounded machine code")
        normalized_errors = sorted(
            {
                _identifier(error, "$.errors", maximum=128)
                for error in errors
            }
        )
        if len(normalized_errors) > 16:
            _fail("quarantine_errors", "at most 16 minimized error codes are allowed")
        try:
            candidate_digest = sha256_hex(canonical_json(_json_value(candidate, "$.candidate")))
        except PeerSnapshotError:
            candidate_digest = sha256_hex(type(candidate).__name__)
        seed = {
            "schema_version": "hapa.language.peer-quarantine.v1",
            "candidate_digest": candidate_digest,
            "reason": reason,
            "errors": normalized_errors,
        }
        fingerprint = sha256_hex(canonical_json(seed))
        with self._exclusive_lock():
            connection = self._connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                inserted = connection.execute(
                    "INSERT OR IGNORE INTO quarantine(fingerprint, candidate_digest, reason, errors_json) VALUES (?, ?, ?, ?)",
                    (fingerprint, candidate_digest, reason, canonical_json(normalized_errors)),
                ).rowcount
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return {
            "fingerprint": fingerprint,
            "candidate_digest": candidate_digest,
            "reason": reason,
            "errors": normalized_errors,
            "idempotent": inserted == 0,
        }

    def quarantine_entries(self) -> List[Dict[str, Any]]:
        connection = self._connection()
        try:
            rows = connection.execute(
                "SELECT fingerprint, candidate_digest, reason, errors_json FROM quarantine ORDER BY fingerprint"
            ).fetchall()
        finally:
            connection.close()
        return [
            {
                "fingerprint": row["fingerprint"],
                "candidate_digest": row["candidate_digest"],
                "reason": row["reason"],
                "errors": json.loads(row["errors_json"]),
            }
            for row in rows
        ]


__all__ = [
    "APPLICATION_ID",
    "BUSY_TIMEOUT_MS",
    "COMMAND_SCHEMA",
    "DATABASE_FILENAME",
    "OBJECT_KINDS",
    "PeerSnapshotConflict",
    "PeerSnapshotError",
    "PeerSnapshotStore",
    "SNAPSHOT_SCHEMA",
    "STORAGE_SCHEMA_VERSION",
    "snapshot_analysis",
    "snapshot_digest",
    "validate_snapshot",
]
