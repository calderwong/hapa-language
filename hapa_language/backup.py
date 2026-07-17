"""Verified backup and recovery for every durable application SQLite ledger.

Bundles contain private/public event-ledger snapshots, the dedicated Card-plane
outbox/receipt spool, a canonical manifest, and a digest of that manifest. They
are plaintext owner-selected backups; no encryption claim is made here.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from .events import GENESIS_DIGEST, canonical_json, utc_now, validate_event
from .card_plane import digest as card_plane_digest, validate_card_event
from .card_plane_outbox import (
    APPLICATION_ID as CARD_PLANE_APPLICATION_ID,
    SCHEMA as CARD_PLANE_SCHEMA,
    SCHEMA_VERSION as CARD_PLANE_SCHEMA_VERSION,
    CardPlaneOutbox,
    CardPlaneOutboxError,
)
from .storage import (
    APPLICATION_ID,
    DATABASE_FILENAMES,
    PARTITIONS,
    STORAGE_SCHEMA_VERSION,
    Storage,
    validate_partition_policy,
)


BACKUP_FORMAT = "hapa.language.backup.v2"
MANIFEST_NAME = "manifest.json"
MANIFEST_DIGEST_NAME = "manifest.sha256"
CARD_PLANE_DATABASE_KEY = "card_plane"
CARD_PLANE_BACKUP_NAME = "card-plane.sqlite3"
CARD_PLANE_LIVE_NAME = "outbox.sqlite3"


def _card_plane_schema_fingerprint(connection: sqlite3.Connection) -> Tuple[Tuple[str, str, str, str], ...]:
    rows = connection.execute(
        """
        SELECT type,name,tbl_name,sql FROM sqlite_master
        WHERE type IN ('table','trigger') AND name NOT LIKE 'sqlite_%'
        ORDER BY type,name
        """
    ).fetchall()
    return tuple(
        (str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in rows
    )


def _expected_card_plane_schema_fingerprint() -> Tuple[Tuple[str, str, str, str], ...]:
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(CARD_PLANE_SCHEMA)
        return _card_plane_schema_fingerprint(connection)
    finally:
        connection.close()


CARD_PLANE_SCHEMA_FINGERPRINT = _expected_card_plane_schema_fingerprint()


class BackupError(RuntimeError):
    """Raised when a backup cannot be created, verified, or restored safely."""


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise BackupError("backup manifest contains duplicate keys")
        value[key] = item
    return value


def _reject_nonfinite(_value: str) -> None:
    raise BackupError("backup manifest contains a non-finite number")


def _sha256_file(path: Path) -> Tuple[str, int]:
    if path.is_symlink():
        raise BackupError("backup paths cannot be symbolic links")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags)
    digest = hashlib.sha256()
    size = 0
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise BackupError("backup member must be a regular file")
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest(), size


def _fsync_regular(path: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise BackupError("backup member must be a regular file")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags)
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise BackupError("backup path must be a real directory")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    details = path.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise BackupError("backup path must be a real directory")
    os.chmod(str(path), 0o700)


def _owner_destination_parent(path: Path) -> None:
    """Prepare an owner-selected parent without changing existing permissions."""

    if path.exists() or path.is_symlink():
        details = path.lstat()
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise BackupError("backup destination parent must be a real directory")
        return
    _private_directory(path)


def _atomic_write(path: Path, value: bytes) -> None:
    _private_directory(path.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".write-", dir=str(path.parent))
    try:
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(value):
            offset += os.write(descriptor, value[offset:])
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, str(path))
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _copy_regular(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise BackupError("backup database member is not a regular file")
    _private_directory(destination.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".copy-", dir=str(destination.parent))
    os.close(descriptor)
    try:
        with source.open("rb") as incoming, open(temporary, "wb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, str(destination))
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _database_audit(
    path: Path,
    partition: str,
    *,
    verifier: Optional[Any],
    require_public_signatures: bool,
) -> Dict[str, Any]:
    errors: List[Dict[str, Any]] = []
    if path.is_symlink() or not path.is_file():
        return {
            "ok": False,
            "partition": partition,
            "events_checked": 0,
            "errors": [{"error": "database_member_missing_or_unsafe"}],
        }
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "partition": partition,
            "events_checked": 0,
            "errors": [{"error": "database_open_failed", "detail": str(exc)}],
        }
    checked = 0
    event_ids: List[str] = []
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append({"error": "sqlite_integrity_failed", "detail": integrity})
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != APPLICATION_ID:
            errors.append({"error": "unexpected_application_id"})
        if user_version > STORAGE_SCHEMA_VERSION:
            errors.append({"error": "database_schema_is_newer_than_runtime"})
        rows = connection.execute(
            """
            SELECT event_id, digest, feed_id, feed_sequence, previous_digest,
                   payload_digest, privacy_class, export_class, envelope_json
            FROM events ORDER BY feed_id, feed_sequence
            """
        ).fetchall()
        grouped: Dict[str, List[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(str(row["feed_id"]), []).append(row)
        for feed_id, feed_rows in sorted(grouped.items()):
            previous = GENESIS_DIGEST
            for expected_sequence, row in enumerate(feed_rows):
                checked += 1
                try:
                    event = json.loads(
                        row["envelope_json"],
                        object_pairs_hook=_reject_duplicate_keys,
                        parse_constant=_reject_nonfinite,
                    )
                except (TypeError, json.JSONDecodeError, BackupError):
                    errors.append({"feed_id": feed_id, "error": "invalid_event_json"})
                    continue
                event_ids.append(str(event.get("event_id")))
                mismatches = [
                    name
                    for name in (
                        "event_id",
                        "digest",
                        "feed_id",
                        "feed_sequence",
                        "previous_digest",
                        "payload_digest",
                        "privacy_class",
                        "export_class",
                    )
                    if event.get(name) != row[name]
                ]
                if mismatches:
                    errors.append(
                        {
                            "event_id": event.get("event_id"),
                            "error": "event_column_mismatch",
                            "fields": mismatches,
                        }
                    )
                validation = validate_event(
                    event,
                    expected_previous_digest=previous,
                    expected_sequence=expected_sequence,
                    verifier=verifier,
                    require_signature=(
                        partition == "public" and require_public_signatures
                    ),
                )
                policy = validate_partition_policy(partition, event)
                validation_errors = list(validation.errors) + list(policy)
                if validation_errors:
                    errors.append(
                        {
                            "event_id": event.get("event_id"),
                            "error": "event_chain_or_policy_invalid",
                            "details": sorted(set(validation_errors)),
                        }
                    )
                previous = str(event.get("digest"))
        return {
            "ok": not errors,
            "partition": partition,
            "events_checked": checked,
            "application_id": application_id,
            "schema_version": user_version,
            "event_ids": event_ids,
            "signature_verification": (
                "performed"
                if partition != "public" or require_public_signatures
                else "not_performed"
            ),
            "errors": errors,
        }
    except sqlite3.Error as exc:
        errors.append({"error": "database_query_failed", "detail": str(exc)})
        return {
            "ok": False,
            "partition": partition,
            "events_checked": checked,
            "event_ids": event_ids,
            "errors": errors,
        }
    finally:
        connection.close()


def _card_plane_audit(path: Path, *, immutable: bool = True) -> Dict[str, Any]:
    errors: List[Dict[str, Any]] = []
    if path.is_symlink() or not path.is_file():
        return {
            "ok": False,
            "partition": CARD_PLANE_DATABASE_KEY,
            "events_checked": 0,
            "receipts_checked": 0,
            "errors": [{"error": "database_member_missing_or_unsafe"}],
        }
    try:
        query = "?mode=ro&immutable=1" if immutable else "?mode=ro"
        connection = sqlite3.connect(path.resolve().as_uri() + query, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "partition": CARD_PLANE_DATABASE_KEY,
            "events_checked": 0,
            "receipts_checked": 0,
            "errors": [{"error": "database_open_failed", "detail": str(exc)}],
        }
    events_checked = 0
    receipts_checked = 0
    quarantine_count = 0
    valid_events: List[Dict[str, Any]] = []
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append({"error": "sqlite_integrity_failed", "detail": integrity})
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != CARD_PLANE_APPLICATION_ID:
            errors.append({"error": "card_plane_application_id_invalid"})
        if schema_version != CARD_PLANE_SCHEMA_VERSION:
            errors.append({"error": "card_plane_schema_version_invalid"})
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            errors.append({"error": "sqlite_foreign_key_failed", "count": len(foreign_keys)})
        expected_tables = {
            "source_heads", "card_outbox", "card_receipts",
            "receipt_quarantine", "idempotency_results",
        }
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            if not str(row[0]).startswith("sqlite_")
        }
        if tables != expected_tables:
            errors.append({"error": "card_plane_tables_inexact"})
        expected_triggers = {
            "card_outbox_no_update", "card_outbox_no_delete",
            "card_receipts_no_update", "card_receipts_no_delete",
            "receipt_quarantine_no_update", "receipt_quarantine_no_delete",
            "idempotency_no_update", "idempotency_no_delete",
        }
        triggers = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).fetchall()
        }
        if triggers != expected_triggers:
            errors.append({"error": "card_plane_immutability_triggers_inexact"})
        if _card_plane_schema_fingerprint(connection) != CARD_PLANE_SCHEMA_FINGERPRINT:
            errors.append({"error": "card_plane_schema_fingerprint_invalid"})
        events = connection.execute(
            "SELECT * FROM card_outbox ORDER BY origin_sequence"
        ).fetchall()
        for row in events:
            events_checked += 1
            try:
                event = json.loads(
                    row["event_json"],
                    object_pairs_hook=_reject_duplicate_keys,
                    parse_constant=_reject_nonfinite,
                )
                validate_card_event(event)
                envelope = event["payload"]["card"]
                if (
                    canonical_json(event) != row["event_json"]
                    or event["event_id"] != row["event_id"]
                    or event["card_id"] != row["card_id"]
                    or event["origin"]["sequence"] != row["origin_sequence"]
                    or event["revision"]["resulting"] != row["revision"]
                    or event["digests"]["event"] != row["event_digest"]
                    or envelope["projections"]["candidate_code"]
                    != row["candidate_code"]
                    or envelope["content"]["digest"] != row["source_digest"]
                ):
                    raise ValueError("event row binding mismatch")
                valid_events.append(event)
            except (TypeError, ValueError, json.JSONDecodeError, BackupError) as exc:
                errors.append(
                    {"event_id": row["event_id"], "error": "card_plane_event_invalid", "detail": str(exc)}
                )
        sequences = sorted(event["origin"]["sequence"] for event in valid_events)
        if sequences != list(range(1, len(events) + 1)):
            errors.append(
                {
                    "error": "card_plane_origin_sequence_invalid",
                    "detail": "origin sequence must be a closed, gap-free history from one",
                }
            )
        histories: Dict[str, List[Dict[str, Any]]] = {}
        for event in valid_events:
            histories.setdefault(event["card_id"], []).append(event)
        for card_id, history in sorted(histories.items()):
            history.sort(key=lambda item: item["revision"]["resulting"])
            revisions = [item["revision"]["resulting"] for item in history]
            if revisions != list(range(1, len(history) + 1)):
                errors.append(
                    {
                        "card_id": card_id,
                        "error": "card_plane_causal_chain_invalid",
                        "detail": "Card revisions must be unique and contiguous from one",
                    }
                )
                continue
            for previous, current in zip(history, history[1:]):
                envelope_revision = current["payload"]["card"]["revision"]
                if (
                    current["revision"]["expected"]
                    != previous["revision"]["resulting"]
                    or current["digests"]["previous_event"]
                    != previous["digests"]["event"]
                    or current["causality"]["causation_id"]
                    != previous["event_id"]
                    or envelope_revision.get("previous_event_digest")
                    != previous["digests"]["event"]
                ):
                    errors.append(
                        {
                            "card_id": card_id,
                            "event_id": current["event_id"],
                            "error": "card_plane_causal_chain_invalid",
                            "detail": "Card revision does not bind exactly to its predecessor",
                        }
                    )
                    break
        receipts = connection.execute(
            "SELECT r.*,o.origin_sequence,o.event_digest FROM card_receipts r JOIN card_outbox o ON o.event_id=r.event_id ORDER BY r.ledger_position"
        ).fetchall()
        for row in receipts:
            receipts_checked += 1
            try:
                receipt = json.loads(
                    row["receipt_json"],
                    object_pairs_hook=_reject_duplicate_keys,
                    parse_constant=_reject_nonfinite,
                )
                CardPlaneOutbox._validate_receipt(receipt, row)
                if (
                    canonical_json(receipt) != row["receipt_json"]
                    or card_plane_digest(receipt) != row["receipt_digest"]
                    or receipt["receipt_id"] != row["receipt_id"]
                    or receipt["ledger_position"] != row["ledger_position"]
                ):
                    raise ValueError("receipt row binding mismatch")
            except (
                TypeError,
                ValueError,
                json.JSONDecodeError,
                BackupError,
                CardPlaneOutboxError,
            ) as exc:
                errors.append(
                    {"event_id": row["event_id"], "error": "card_plane_receipt_invalid", "detail": str(exc)}
                )
        quarantines = connection.execute(
            "SELECT * FROM receipt_quarantine ORDER BY quarantine_id"
        ).fetchall()
        quarantine_count = len(quarantines)
        for row in quarantines:
            try:
                value = json.loads(
                    row["receipt_json"],
                    object_pairs_hook=_reject_duplicate_keys,
                    parse_constant=_reject_nonfinite,
                )
                if not isinstance(value, Mapping):
                    raise ValueError("quarantine receipt must be an object")
                if canonical_json(value) != row["receipt_json"]:
                    raise ValueError("quarantine JSON is not canonical")
                contained_event = str(value.get("event_id") or "") or None
                if contained_event != row["event_id"]:
                    raise ValueError("quarantine event binding mismatch")
                if not isinstance(row["reason"], str) or not row["reason"]:
                    raise ValueError("quarantine reason is empty")
            except (TypeError, ValueError, json.JSONDecodeError, BackupError) as exc:
                errors.append(
                    {
                        "event_id": row["event_id"],
                        "error": "card_plane_quarantine_invalid",
                        "detail": str(exc),
                    }
                )
        idempotency_rows = connection.execute(
            "SELECT * FROM idempotency_results ORDER BY idempotency_key"
        ).fetchall()
        for row in idempotency_rows:
            try:
                value = json.loads(
                    row["result_json"],
                    object_pairs_hook=_reject_duplicate_keys,
                    parse_constant=_reject_nonfinite,
                )
                if not isinstance(value, Mapping):
                    raise ValueError("idempotency result must be an object")
                if canonical_json(value) != row["result_json"]:
                    raise ValueError("idempotency JSON is not canonical")
                if (
                    not isinstance(row["operation"], str)
                    or not row["operation"]
                    or not isinstance(row["request_digest"], str)
                    or not row["request_digest"].startswith("sha256:")
                ):
                    raise ValueError("idempotency binding is invalid")
            except (TypeError, ValueError, json.JSONDecodeError, BackupError) as exc:
                errors.append(
                    {
                        "error": "card_plane_idempotency_invalid",
                        "detail": str(exc),
                    }
                )
        head_rows = connection.execute(
            "SELECT * FROM source_heads ORDER BY card_id"
        ).fetchall()
        expected_heads = {
            row["card_id"]: row
            for row in connection.execute(
                """
                SELECT o.* FROM card_outbox o
                WHERE o.origin_sequence=(
                  SELECT max(candidate.origin_sequence)
                  FROM card_outbox candidate
                  WHERE candidate.card_id=o.card_id
                )
                """
            ).fetchall()
        }
        if {row["card_id"] for row in head_rows} != set(expected_heads):
            errors.append({"error": "card_plane_source_heads_inexact"})
        else:
            for head in head_rows:
                event = expected_heads[head["card_id"]]
                if (
                    head["candidate_code"] != event["candidate_code"]
                    or head["revision"] != event["revision"]
                    or head["source_digest"] != event["source_digest"]
                    or head["last_event_id"] != event["event_id"]
                    or not isinstance(head["updated_at"], str)
                    or not head["updated_at"]
                ):
                    errors.append(
                        {
                            "card_id": head["card_id"],
                            "error": "card_plane_source_head_binding_invalid",
                        }
                    )
    except sqlite3.Error as exc:
        errors.append({"error": "database_query_failed", "detail": str(exc)})
    finally:
        connection.close()
    return {
        "ok": not errors,
        "partition": CARD_PLANE_DATABASE_KEY,
        "events_checked": events_checked,
        "receipts_checked": receipts_checked,
        "quarantine_count": quarantine_count,
        "errors": errors,
    }


CARD_PLANE_IMMUTABLE_KEYS = {
    "card_outbox": "event_id",
    "card_receipts": "receipt_id",
    "receipt_quarantine": "quarantine_id",
    "idempotency_results": "idempotency_key",
}


def _card_plane_immutable_rows(
    path: Path, *, immutable: bool
) -> Dict[str, Dict[str, Tuple[Any, ...]]]:
    result: Dict[str, Dict[str, Tuple[Any, ...]]] = {
        table: {} for table in CARD_PLANE_IMMUTABLE_KEYS
    }
    if not path.exists():
        return result
    if path.is_symlink() or not path.is_file():
        raise BackupError("live Card-plane database is unsafe")
    query = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    connection = sqlite3.connect(path.resolve().as_uri() + query, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        for table, key_field in CARD_PLANE_IMMUTABLE_KEYS.items():
            rows = connection.execute("SELECT * FROM " + table).fetchall()
            for row in rows:
                key = str(row[key_field])
                result[table][key] = tuple(row[name] for name in row.keys())
    except sqlite3.Error as exc:
        raise BackupError("Card-plane immutable history is unreadable") from exc
    finally:
        connection.close()
    return result


def _card_plane_restore_selection(live: Path, backup: Path) -> str:
    """Choose only an existing immutable superset; never regress or merge history."""

    live_rows = _card_plane_immutable_rows(live, immutable=False)
    backup_rows = _card_plane_immutable_rows(backup, immutable=True)
    live_subset = True
    backup_subset = True
    for table in CARD_PLANE_IMMUTABLE_KEYS:
        live_table = live_rows[table]
        backup_table = backup_rows[table]
        for key in set(live_table).intersection(backup_table):
            if live_table[key] != backup_table[key]:
                raise BackupError("Card-plane restore conflicts with immutable history")
        if not set(live_table).issubset(backup_table):
            live_subset = False
        if not set(backup_table).issubset(live_table):
            backup_subset = False
    if backup_subset:
        return "preserve_live_superset"
    if live_subset:
        return "install_backup_superset"
    raise BackupError("Card-plane restore histories diverge without a safe superset")


def _rebuild_card_plane_source_heads(path: Path) -> None:
    connection = sqlite3.connect(str(path), isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM source_heads")
        connection.execute(
            """
            INSERT INTO source_heads(
              card_id,candidate_code,revision,source_digest,last_event_id,updated_at
            )
            SELECT o.card_id,o.candidate_code,o.revision,o.source_digest,
                   o.event_id,o.staged_at
            FROM card_outbox o
            WHERE o.origin_sequence = (
              SELECT max(candidate.origin_sequence)
              FROM card_outbox candidate
              WHERE candidate.card_id=o.card_id
            )
            ORDER BY o.card_id
            """
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


class BackupManager:
    """Create verified database snapshots and restore them with rollback custody."""

    def __init__(
        self, state_root: Union[str, Path, Storage], *, verifier: Optional[Any] = None
    ) -> None:
        if isinstance(state_root, Storage):
            self.storage = state_root
            self.state_root = state_root.state_root
        else:
            self.state_root = Path(state_root).expanduser().resolve()
            self.storage = Storage(self.state_root)
        self.verifier = verifier
        self.backup_root = self.state_root / "backups"

    def _validated_card_plane_outbox(self) -> CardPlaneOutbox:
        """Apply the live spool's fail-closed containment and identity checks."""

        try:
            return CardPlaneOutbox(self.state_root)
        except CardPlaneOutboxError as exc:
            raise BackupError("live Card-plane database failed preflight") from exc

    @staticmethod
    def _validate_destination_path(destination_path: Path, database_root: Path) -> None:
        if destination_path.exists() or destination_path.is_symlink():
            raise BackupError("backup destination must not already exist")
        if _inside(destination_path, database_root):
            raise BackupError("backup destination cannot be inside the live database directory")
        ancestor = destination_path.parent
        while not ancestor.exists() and not ancestor.is_symlink():
            parent = ancestor.parent
            if parent == ancestor:
                break
            ancestor = parent
        if ancestor.is_symlink():
            raise BackupError("backup destination ancestor cannot be a symbolic link")
        if not ancestor.is_dir():
            raise BackupError("backup destination ancestor must be a directory")

    def validate_destination(
        self, destination: Optional[Union[str, Path]] = None
    ) -> Dict[str, Any]:
        """Validate structural create eligibility without changing the filesystem."""

        if self.backup_root.exists() or self.backup_root.is_symlink():
            details = self.backup_root.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                raise BackupError("backup root must be a real directory")
        if destination is None:
            destination_path = self.backup_root / "backup-dry-run-reservation"
        else:
            selected = Path(destination).expanduser().absolute()
            if selected.is_symlink():
                raise BackupError("backup destination cannot be a symbolic link")
            destination_path = selected.resolve(strict=False)
        self._validate_destination_path(destination_path, self.storage.database_root)
        self._validate_destination_path(destination_path, self.state_root / "card-plane")
        return {
            "ok": True,
            "eligible": True,
            "destination": None if destination is None else str(destination_path),
        }

    def _snapshot(
        self,
        partition: str,
        destination: Path,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> None:
        source = self.storage.connect(partition)
        target = sqlite3.connect(str(destination))
        try:
            source.backup(
                target,
                pages=256,
                progress=(
                    None
                    if progress is None
                    else lambda _status, _remaining, _total: progress()
                ),
            )
            target.commit()
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("SQLite snapshot integrity check failed")
            target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            target.close()
            source.close()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(destination) + suffix)
            try:
                sidecar.unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)
        _fsync_regular(destination)

    def _snapshot_card_plane(
        self,
        destination: Path,
        *,
        progress: Optional[Callable[[], None]] = None,
    ) -> None:
        live = self.state_root / "card-plane" / CARD_PLANE_LIVE_NAME
        outbox = self._validated_card_plane_outbox()
        target = sqlite3.connect(str(destination))
        source: Optional[sqlite3.Connection] = None
        try:
            if live.exists():
                # Reuse the outbox's preflight plus post-open identity/object
                # recheck so backup never bypasses its owner/mode/link/schema
                # containment boundary.
                source = outbox._connect(readonly=True)
                source.backup(
                    target,
                    pages=256,
                    progress=(
                        None
                        if progress is None
                        else lambda _status, _remaining, _total: progress()
                    ),
                )
            else:
                target.execute(
                    "PRAGMA application_id=%d" % CARD_PLANE_APPLICATION_ID
                )
                target.execute(
                    "PRAGMA user_version=%d" % CARD_PLANE_SCHEMA_VERSION
                )
                target.executescript(CARD_PLANE_SCHEMA)
            target.commit()
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("Card-plane snapshot integrity check failed")
            target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            # A restored spool must support read-only status before the next
            # mutation has an opportunity to create WAL shared-memory files.
            target.execute("PRAGMA journal_mode=DELETE")
        finally:
            if source is not None:
                source.close()
            target.close()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(destination) + suffix)
            try:
                sidecar.unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)
        _fsync_regular(destination)

    def create(
        self,
        destination: Optional[Union[str, Path]] = None,
        *,
        operation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.validate_destination(destination)
        _private_directory(self.backup_root)
        backup_id = "urn:hapa:language:backup:" + str(uuid.uuid4())
        if destination is None:
            destination_path = self.backup_root / ("backup-" + backup_id.rsplit(":", 1)[-1])
        else:
            selected = Path(destination).expanduser().absolute()
            if selected.is_symlink():
                raise BackupError("backup destination cannot be a symbolic link")
            destination_path = selected.resolve(strict=False)
        self._validate_destination_path(destination_path, self.storage.database_root)
        self._validate_destination_path(destination_path, self.state_root / "card-plane")
        _owner_destination_parent(destination_path.parent)
        staging: Optional[Path] = Path(
            tempfile.mkdtemp(prefix=".backup-stage-", dir=str(destination_path.parent))
        )
        try:
            databases: Dict[str, Dict[str, Any]] = {}
            audits: Dict[str, Dict[str, Any]] = {}
            for partition in sorted(PARTITIONS):
                filename = DATABASE_FILENAMES[partition]
                snapshot = staging / filename
                self._snapshot(partition, snapshot)
                digest, size = _sha256_file(snapshot)
                databases[partition] = {
                    "path": filename,
                    "sha256": digest,
                    "byte_length": size,
                }
                audits[partition] = _database_audit(
                    snapshot,
                    partition,
                    verifier=self.verifier,
                    require_public_signatures=self.verifier is not None,
                )
                audits[partition].pop("event_ids", None)
            card_plane_snapshot = staging / CARD_PLANE_BACKUP_NAME
            self._snapshot_card_plane(card_plane_snapshot)
            card_plane_sha256, card_plane_size = _sha256_file(card_plane_snapshot)
            databases[CARD_PLANE_DATABASE_KEY] = {
                "path": CARD_PLANE_BACKUP_NAME,
                "sha256": card_plane_sha256,
                "byte_length": card_plane_size,
            }
            audits[CARD_PLANE_DATABASE_KEY] = _card_plane_audit(
                card_plane_snapshot
            )
            if any(audit.get("ok") is not True for audit in audits.values()):
                raise BackupError("backup snapshot audit failed")
            manifest = {
                "format": BACKUP_FORMAT,
                "backup_id": backup_id,
                "created_at": utc_now(),
                "protection": "plaintext-owner-selected-copy",
                "contains_private_data": True,
                "scope": ["private", "public", CARD_PLANE_DATABASE_KEY],
                "databases": databases,
                "chain_audit": audits,
                "excluded_by_default": [
                    "bearer tokens",
                    "bootstrap secrets",
                    "identity private keys",
                    "sessions",
                    "artifact bytes",
                ],
            }
            if operation_id is not None:
                if not isinstance(operation_id, str) or not operation_id:
                    raise BackupError("backup operation identity is invalid")
                manifest["operation_id"] = operation_id
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            _atomic_write(staging / MANIFEST_NAME, manifest_bytes)
            manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
            _atomic_write(staging / MANIFEST_DIGEST_NAME, (manifest_digest + "\n").encode("ascii"))
            _fsync_directory(staging)
            os.replace(str(staging), str(destination_path))
            staging = None
            _fsync_directory(destination_path.parent)
            result = {
                "ok": True,
                "backup_id": backup_id,
                "created_at": manifest["created_at"],
                "path": str(destination_path),
                "manifest_digest": manifest_digest,
                "contains_private_data": True,
                "protection": "plaintext-owner-selected-copy",
                "databases": databases,
            }
            if operation_id is not None:
                result["operation_id"] = operation_id
            return result
        finally:
            if staging is not None and staging.exists():
                shutil.rmtree(str(staging))

    create_backup = create

    def verify(
        self,
        backup_path: Union[str, Path],
        *,
        verifier: Optional[Any] = None,
        require_public_signatures: bool = True,
    ) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        errors: List[Dict[str, Any]] = []
        if bundle.is_symlink() or not bundle.is_dir():
            return {"ok": False, "path": str(bundle), "errors": [{"error": "unsafe_backup_directory"}]}
        expected_members = {
            DATABASE_FILENAMES["private"],
            DATABASE_FILENAMES["public"],
            CARD_PLANE_BACKUP_NAME,
            MANIFEST_NAME,
            MANIFEST_DIGEST_NAME,
        }
        try:
            actual_members = {item.name for item in bundle.iterdir()}
        except OSError:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "backup_members_unreadable"}],
            }
        legacy_v1_members = {
            DATABASE_FILENAMES["private"],
            DATABASE_FILENAMES["public"],
            MANIFEST_NAME,
            MANIFEST_DIGEST_NAME,
        }
        if actual_members == legacy_v1_members:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [
                    {
                        "error": "legacy_backup_v1_not_supported",
                        "supported_format": BACKUP_FORMAT,
                    }
                ],
            }
        if actual_members != expected_members:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [
                    {
                        "error": "backup_members_inexact",
                        "missing_count": len(expected_members.difference(actual_members)),
                        "unexpected_count": len(actual_members.difference(expected_members)),
                    }
                ],
            }
        manifest_path = bundle / MANIFEST_NAME
        digest_path = bundle / MANIFEST_DIGEST_NAME
        try:
            actual_manifest_digest, _ = _sha256_file(manifest_path)
            if digest_path.is_symlink():
                raise BackupError("manifest digest cannot be a symbolic link")
            digest_bytes = digest_path.read_bytes()
            expected_manifest_digest = digest_bytes.decode("ascii").strip()
            if expected_manifest_digest != actual_manifest_digest:
                errors.append({"error": "manifest_digest_mismatch"})
            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_nonfinite,
            )
        except (OSError, UnicodeError, json.JSONDecodeError, BackupError) as exc:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "manifest_unreadable", "detail": str(exc)}],
            }
        if not isinstance(manifest, Mapping):
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "manifest_invalid"}],
            }
        if manifest.get("format") != BACKUP_FORMAT:
            errors.append({"error": "unsupported_backup_format"})
        if manifest.get("scope") != ["private", "public", CARD_PLANE_DATABASE_KEY]:
            errors.append({"error": "partition_scope_incomplete"})
        if manifest.get("protection") != "plaintext-owner-selected-copy":
            errors.append({"error": "backup_protection_claim_is_not_supported"})
        if manifest.get("contains_private_data") is not True:
            errors.append({"error": "backup_private_data_flag_invalid"})
        audits: Dict[str, Dict[str, Any]] = {}
        all_event_ids: Dict[str, set] = {}
        database_entries = manifest.get("databases")
        if not isinstance(database_entries, Mapping):
            errors.append({"error": "database_manifest_missing"})
            database_entries = {}
        selected_verifier = verifier if verifier is not None else self.verifier
        for partition in sorted(PARTITIONS):
            entry = database_entries.get(partition)
            expected_name = DATABASE_FILENAMES[partition]
            if not isinstance(entry, Mapping) or entry.get("path") != expected_name:
                errors.append({"partition": partition, "error": "database_manifest_invalid"})
                continue
            member = bundle / expected_name
            try:
                digest, size = _sha256_file(member)
                if digest != entry.get("sha256"):
                    errors.append({"partition": partition, "error": "database_digest_mismatch"})
                if size != entry.get("byte_length"):
                    errors.append({"partition": partition, "error": "database_length_mismatch"})
            except (OSError, BackupError) as exc:
                errors.append({"partition": partition, "error": "database_member_unreadable", "detail": str(exc)})
                continue
            audit = _database_audit(
                member,
                partition,
                verifier=selected_verifier,
                require_public_signatures=require_public_signatures,
            )
            all_event_ids[partition] = set(audit.pop("event_ids", []))
            audits[partition] = audit
            if not audit["ok"]:
                errors.append({"partition": partition, "error": "database_chain_invalid", "details": audit["errors"]})
        card_plane_entry = database_entries.get(CARD_PLANE_DATABASE_KEY)
        if (
            not isinstance(card_plane_entry, Mapping)
            or card_plane_entry.get("path") != CARD_PLANE_BACKUP_NAME
        ):
            errors.append(
                {
                    "partition": CARD_PLANE_DATABASE_KEY,
                    "error": "database_manifest_invalid",
                }
            )
        else:
            card_plane_member = bundle / CARD_PLANE_BACKUP_NAME
            try:
                digest, size = _sha256_file(card_plane_member)
                if digest != card_plane_entry.get("sha256"):
                    errors.append(
                        {
                            "partition": CARD_PLANE_DATABASE_KEY,
                            "error": "database_digest_mismatch",
                        }
                    )
                if size != card_plane_entry.get("byte_length"):
                    errors.append(
                        {
                            "partition": CARD_PLANE_DATABASE_KEY,
                            "error": "database_length_mismatch",
                        }
                    )
            except (OSError, BackupError) as exc:
                errors.append(
                    {
                        "partition": CARD_PLANE_DATABASE_KEY,
                        "error": "database_member_unreadable",
                        "detail": str(exc),
                    }
                )
            else:
                card_plane_audit = _card_plane_audit(card_plane_member)
                audits[CARD_PLANE_DATABASE_KEY] = card_plane_audit
                if not card_plane_audit["ok"]:
                    errors.append(
                        {
                            "partition": CARD_PLANE_DATABASE_KEY,
                            "error": "database_chain_invalid",
                            "details": card_plane_audit["errors"],
                        }
                    )
        overlap = all_event_ids.get("private", set()).intersection(all_event_ids.get("public", set()))
        if overlap:
            errors.append({"error": "event_identity_crosses_privacy_partition", "event_ids": sorted(overlap)})
        return {
            "ok": not errors,
            "path": str(bundle),
            "backup_id": manifest.get("backup_id"),
            "manifest_digest": actual_manifest_digest,
            "manifest": manifest,
            "chain_audit": audits,
            "errors": errors,
        }

    verify_backup = verify

    def restore(
        self,
        backup_path: Union[str, Path],
        *,
        verifier: Optional[Any] = None,
        rollback_destination: Optional[Union[str, Path]] = None,
    ) -> Dict[str, Any]:
        selected_verifier = verifier if verifier is not None else self.verifier
        verification = self.verify(
            backup_path,
            verifier=selected_verifier,
            require_public_signatures=True,
        )
        if not verification["ok"]:
            raise BackupError("backup verification failed: " + canonical_json(verification["errors"]))
        bundle = Path(backup_path).expanduser().absolute()
        if _inside(bundle, self.storage.database_root):
            raise BackupError("backup source cannot be inside the live database directory")
        rollback = self.create(rollback_destination)
        stage_root = Path(tempfile.mkdtemp(prefix=".restore-stage-", dir=str(self.state_root)))
        migration_audit: Dict[str, Dict[str, Any]] = {}
        try:
            stage_database = stage_root / "database"
            _private_directory(stage_database)
            stage_card_plane = stage_root / "card-plane"
            _private_directory(stage_card_plane)
            staged_card_plane_database = stage_card_plane / CARD_PLANE_LIVE_NAME
            _copy_regular(
                bundle / CARD_PLANE_BACKUP_NAME, staged_card_plane_database
            )
            before_versions: Dict[str, int] = {}
            for partition in sorted(PARTITIONS):
                filename = DATABASE_FILENAMES[partition]
                destination = stage_database / filename
                _copy_regular(bundle / filename, destination)
                connection = sqlite3.connect(str(destination))
                try:
                    before_versions[partition] = int(connection.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    connection.close()
            staged_store = Storage(stage_root)
            for partition in sorted(PARTITIONS):
                chain = staged_store.verify_chains(partition, verifier=selected_verifier)
                if not chain["ok"]:
                    raise BackupError("staged database chain failed after migration")
                first = staged_store.rebuild_projections(partition)
                second = staged_store.rebuild_projections(partition)
                deterministic = first.projection_digest == second.projection_digest
                if not deterministic:
                    raise BackupError("projection rebuild is not deterministic")
                connection = staged_store.connect(partition)
                try:
                    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    after_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    connection.close()
                if integrity != "ok":
                    raise BackupError("staged database integrity failed after migration")
                migration_audit[partition] = {
                    "schema_version_before": before_versions[partition],
                    "schema_version_after": after_version,
                    "events_replayed": second.event_count,
                    "projection_count": second.projection_count,
                    "projection_digest": second.projection_digest,
                    "deterministic": deterministic,
                }
            card_plane_audit = _card_plane_audit(staged_card_plane_database)
            if not card_plane_audit["ok"]:
                raise BackupError("staged Card-plane database failed verification")
            live_card_plane_database = (
                self.state_root / "card-plane" / CARD_PLANE_LIVE_NAME
            )
            live_card_plane_audit: Optional[Dict[str, Any]] = None
            if live_card_plane_database.exists():
                # The rollback snapshot already applies this boundary. Repeat
                # it immediately before restore comparison so the live audit
                # never opens an uncontained or foreign spool.
                self._validated_card_plane_outbox()
                live_card_plane_audit = _card_plane_audit(
                    live_card_plane_database, immutable=False
                )
                if not live_card_plane_audit["ok"]:
                    raise BackupError(
                        "live Card-plane database failed verification"
                    )
            card_plane_selection = _card_plane_restore_selection(
                live_card_plane_database, staged_card_plane_database
            )
            if card_plane_selection == "install_backup_superset":
                _rebuild_card_plane_source_heads(staged_card_plane_database)
                selected_card_plane_audit = _card_plane_audit(
                    staged_card_plane_database
                )
                if not selected_card_plane_audit["ok"]:
                    raise BackupError(
                        "rebuilt staged Card-plane database failed verification"
                    )
            elif live_card_plane_audit is not None:
                selected_card_plane_audit = live_card_plane_audit
            else:
                # Equal empty histories preserve the absent local spool.  The
                # verified empty backup audit is the exact zero-count witness.
                selected_card_plane_audit = card_plane_audit
            migration_audit[CARD_PLANE_DATABASE_KEY] = {
                "schema": "dedicated_card_plane_spool_v1",
                "events_checked": selected_card_plane_audit["events_checked"],
                "receipts_checked": selected_card_plane_audit["receipts_checked"],
                "quarantine_count": selected_card_plane_audit["quarantine_count"],
                "deterministic": True,
                "restore_selection": card_plane_selection,
            }

            database_root = self.storage.database_root
            if database_root.is_symlink() or not database_root.is_dir():
                raise BackupError("live database root is unsafe")
            card_plane_root = self.state_root / "card-plane"
            if card_plane_root.exists() or card_plane_root.is_symlink():
                details = card_plane_root.lstat()
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                    raise BackupError("live Card-plane root is unsafe")
            displacement_id = str(uuid.uuid4())
            displaced = self.state_root / (".restore-displaced-" + displacement_id)
            displaced_card_plane = self.state_root / (
                ".restore-card-plane-displaced-" + displacement_id
            )
            os.replace(str(database_root), str(displaced))
            card_plane_was_present = card_plane_root.exists()
            try:
                os.replace(str(stage_database), str(database_root))
                if card_plane_selection == "install_backup_superset":
                    if card_plane_was_present:
                        os.replace(str(card_plane_root), str(displaced_card_plane))
                    os.replace(str(stage_card_plane), str(card_plane_root))
            except Exception:
                if displaced_card_plane.exists():
                    if card_plane_root.exists():
                        shutil.rmtree(str(card_plane_root))
                    os.replace(str(displaced_card_plane), str(card_plane_root))
                elif (
                    card_plane_selection == "install_backup_superset"
                    and not card_plane_was_present
                    and card_plane_root.exists()
                ):
                    shutil.rmtree(str(card_plane_root))
                if database_root.exists():
                    shutil.rmtree(str(database_root))
                if displaced.exists():
                    os.replace(str(displaced), str(database_root))
                raise
            shutil.rmtree(str(displaced))
            if displaced_card_plane.exists():
                shutil.rmtree(str(displaced_card_plane))
            receipt: Dict[str, Any] = {
                "ok": True,
                "restore_id": "urn:hapa:language:restore:" + str(uuid.uuid4()),
                "restored_at": utc_now(),
                "backup_id": verification["backup_id"],
                "manifest_digest": verification["manifest_digest"],
                "rollback_backup": rollback["path"],
                "migration_audit": migration_audit,
            }
            audit_root = self.state_root / "recovery"
            _private_directory(audit_root)
            audit_path = audit_root / (receipt["restore_id"].rsplit(":", 1)[-1] + ".json")
            receipt["audit_path"] = str(audit_path)
            _atomic_write(audit_path, (canonical_json(receipt) + "\n").encode("utf-8"))
            return receipt
        finally:
            if stage_root.exists():
                shutil.rmtree(str(stage_root))

    restore_backup = restore


def create_backup(
    state_root: Union[str, Path, Storage],
    destination: Optional[Union[str, Path]] = None,
    *,
    verifier: Optional[Any] = None,
) -> Dict[str, Any]:
    return BackupManager(state_root, verifier=verifier).create(destination)


def verify_backup(
    backup_path: Union[str, Path],
    *,
    state_root: Optional[Union[str, Path, Storage]] = None,
    verifier: Optional[Any] = None,
) -> Dict[str, Any]:
    if state_root is None:
        # Verification does not consume the manager's live databases, but a
        # temporary state root keeps construction free of ambient user state.
        temporary = tempfile.TemporaryDirectory()
        try:
            return BackupManager(temporary.name, verifier=verifier).verify(
                backup_path, verifier=verifier
            )
        finally:
            temporary.cleanup()
    return BackupManager(state_root, verifier=verifier).verify(backup_path, verifier=verifier)


def restore_backup(
    state_root: Union[str, Path, Storage],
    backup_path: Union[str, Path],
    *,
    verifier: Optional[Any] = None,
    rollback_destination: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    return BackupManager(state_root, verifier=verifier).restore(
        backup_path,
        verifier=verifier,
        rollback_destination=rollback_destination,
    )


DatabaseBackup = BackupManager
