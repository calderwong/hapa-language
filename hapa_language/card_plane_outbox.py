"""Private local spool for offline Universal Hapa Card handoff.

The spool never contacts Anvil, Overwind, or another process.  It persists
origin events and imports operator-attested objects declaring durable Postgres
receipts. Shape and bindings are verified; producer authenticity is not.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .card_plane import (
    ORIGIN_NODE,
    STATUS_SCHEMA,
    CardPlaneError,
    build_card_event,
    canonical_card_id,
    digest,
    source_digest,
    validate_card_event,
)
from .events import canonical_json, utc_now


class CardPlaneOutboxError(RuntimeError):
    pass


APPLICATION_ID = 0x484C4350  # HLCP
SCHEMA_VERSION = 1
SIGNED_64_BIT_MAX = 9223372036854775807


SCHEMA = """
CREATE TABLE IF NOT EXISTS source_heads(
  card_id TEXT PRIMARY KEY,
  candidate_code TEXT NOT NULL UNIQUE,
  revision INTEGER NOT NULL CHECK(revision >= 1),
  source_digest TEXT NOT NULL,
  last_event_id TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS card_outbox(
  event_id TEXT PRIMARY KEY,
  origin_sequence INTEGER NOT NULL UNIQUE CHECK(origin_sequence >= 1),
  card_id TEXT NOT NULL,
  candidate_code TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK(revision >= 1),
  source_digest TEXT NOT NULL,
  event_digest TEXT NOT NULL UNIQUE,
  event_json TEXT NOT NULL,
  staged_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN
  SELECT RAISE(ABORT, 'Card-plane events are immutable');
END;
CREATE TRIGGER IF NOT EXISTS card_outbox_no_delete BEFORE DELETE ON card_outbox BEGIN
  SELECT RAISE(ABORT, 'Card-plane events are immutable');
END;
CREATE TABLE IF NOT EXISTS card_receipts(
  receipt_id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL UNIQUE REFERENCES card_outbox(event_id),
  card_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  ledger_position INTEGER NOT NULL UNIQUE CHECK(ledger_position >= 1),
  receipt_digest TEXT NOT NULL UNIQUE,
  receipt_json TEXT NOT NULL,
  acknowledged_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS card_receipts_no_update BEFORE UPDATE ON card_receipts BEGIN
  SELECT RAISE(ABORT, 'Card-plane receipts are immutable');
END;
CREATE TRIGGER IF NOT EXISTS card_receipts_no_delete BEFORE DELETE ON card_receipts BEGIN
  SELECT RAISE(ABORT, 'Card-plane receipts are immutable');
END;
CREATE TABLE IF NOT EXISTS receipt_quarantine(
  quarantine_id TEXT PRIMARY KEY,
  event_id TEXT,
  reason TEXT NOT NULL,
  receipt_json TEXT NOT NULL,
  recorded_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS receipt_quarantine_no_update BEFORE UPDATE ON receipt_quarantine BEGIN
  SELECT RAISE(ABORT, 'Card-plane receipt quarantine is immutable');
END;
CREATE TRIGGER IF NOT EXISTS receipt_quarantine_no_delete BEFORE DELETE ON receipt_quarantine BEGIN
  SELECT RAISE(ABORT, 'Card-plane receipt quarantine is immutable');
END;
CREATE TABLE IF NOT EXISTS idempotency_results(
  idempotency_key TEXT PRIMARY KEY,
  operation TEXT NOT NULL,
  request_digest TEXT NOT NULL,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS idempotency_no_update BEFORE UPDATE ON idempotency_results BEGIN
  SELECT RAISE(ABORT, 'Card-plane idempotency results are immutable');
END;
CREATE TRIGGER IF NOT EXISTS idempotency_no_delete BEFORE DELETE ON idempotency_results BEGIN
  SELECT RAISE(ABORT, 'Card-plane idempotency results are immutable');
END;
"""


def _same_object(left: os.stat_result, right: os.stat_result) -> bool:
    return left.st_dev == right.st_dev and left.st_ino == right.st_ino


def _owner_only(details: os.stat_result) -> bool:
    return (
        (not hasattr(os, "geteuid") or details.st_uid == os.geteuid())
        and stat.S_IMODE(details.st_mode) & 0o077 == 0
    )


def _safe_regular(details: os.stat_result) -> bool:
    return (
        stat.S_ISREG(details.st_mode)
        and details.st_nlink == 1
        and _owner_only(details)
    )


def _schema_fingerprint(
    connection: sqlite3.Connection,
) -> tuple:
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


def _expected_schema_fingerprint() -> tuple:
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(SCHEMA)
        return _schema_fingerprint(connection)
    finally:
        connection.close()


SCHEMA_FINGERPRINT = _expected_schema_fingerprint()


def _safe_directory(path: Path) -> None:
    try:
        details = path.lstat()
    except FileNotFoundError:
        path.mkdir(parents=True, mode=0o700)
        details = path.lstat()
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or not _owner_only(details)
    ):
        raise CardPlaneOutboxError("Card-plane state path is unsafe")
    os.chmod(str(path), 0o700)


class CardPlaneOutbox:
    def __init__(self, state_root: Path, *, create: bool = False) -> None:
        self.root = Path(state_root) / "card-plane"
        self.path = self.root / "outbox.sqlite3"
        if self.root.exists() or self.root.is_symlink():
            details = self.root.lstat()
            if (
                stat.S_ISLNK(details.st_mode)
                or not stat.S_ISDIR(details.st_mode)
                or not _owner_only(details)
            ):
                raise CardPlaneOutboxError("Card-plane state path is unsafe")
        self._preflight_existing()
        if create:
            self._initialize()

    def _preflight_existing(self) -> Optional[os.stat_result]:
        if not self.path.exists() and not self.path.is_symlink():
            return None
        try:
            details = self.path.lstat()
        except OSError as exc:
            raise CardPlaneOutboxError("Card-plane database path is unsafe") from exc
        if self.path.is_symlink() or not _safe_regular(details):
            raise CardPlaneOutboxError("Card-plane database path is unsafe")
        for suffix in ("-journal", "-shm", "-wal"):
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                try:
                    sidecar_details = sidecar.lstat()
                except OSError as exc:
                    raise CardPlaneOutboxError(
                        "Card-plane database sidecar is unsafe"
                    ) from exc
                if sidecar.is_symlink() or not _safe_regular(sidecar_details):
                    raise CardPlaneOutboxError(
                        "Card-plane database sidecar is unsafe"
                    )
        if details.st_size == 0:
            raise CardPlaneOutboxError("Card-plane database identity is invalid")
        try:
            connection = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro&immutable=1",
                uri=True,
                isolation_level=None,
            )
        except sqlite3.Error as exc:
            raise CardPlaneOutboxError(
                "Card-plane database identity is unreadable"
            ) from exc
        try:
            application_id = int(
                connection.execute("PRAGMA application_id").fetchone()[0]
            )
            schema_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            if (
                application_id != APPLICATION_ID
                or schema_version != SCHEMA_VERSION
                or _schema_fingerprint(connection) != SCHEMA_FINGERPRINT
            ):
                raise CardPlaneOutboxError(
                    "Card-plane database identity is invalid"
                )
        except sqlite3.Error as exc:
            raise CardPlaneOutboxError(
                "Card-plane database identity is unreadable"
            ) from exc
        finally:
            connection.close()
        current = self.path.lstat()
        if not _safe_regular(current) or not _same_object(details, current):
            raise CardPlaneOutboxError("Card-plane database path is unsafe")
        return details

    def _initialize(self) -> None:
        _safe_directory(self.root)
        connection = self._connect(create=True)
        try:
            connection.executescript(SCHEMA)
            connection.commit()
        finally:
            connection.close()

    def _connect(
        self, *, create: bool = False, readonly: bool = False
    ) -> sqlite3.Connection:
        expected = self._preflight_existing()
        if readonly:
            if expected is None:
                connection = sqlite3.connect(":memory:", isolation_level=None)
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA foreign_keys=ON")
                connection.executescript(SCHEMA)
                return connection
            connection = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=5,
                isolation_level=None,
            )
        else:
            if not create and expected is None:
                raise CardPlaneOutboxError("Card-plane outbox has not been staged")
            connection = sqlite3.connect(
                str(self.path), timeout=5, isolation_level=None
            )
        connection.row_factory = sqlite3.Row
        if expected is not None:
            try:
                if (
                    int(connection.execute("PRAGMA application_id").fetchone()[0])
                    != APPLICATION_ID
                    or int(connection.execute("PRAGMA user_version").fetchone()[0])
                    != SCHEMA_VERSION
                    or _schema_fingerprint(connection) != SCHEMA_FINGERPRINT
                ):
                    raise CardPlaneOutboxError(
                        "Card-plane database identity is invalid"
                    )
                current = self.path.lstat()
                if not _safe_regular(current) or not _same_object(expected, current):
                    raise CardPlaneOutboxError(
                        "Card-plane database path is unsafe"
                    )
            except Exception:
                connection.close()
                raise
        connection.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            # DELETE mode keeps completed state self-contained in one file, so
            # status/export can later open it read-only without creating WAL
            # shared-memory sidecars. FULL still makes commits durable.
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            if expected is None:
                connection.execute("PRAGMA application_id=%d" % APPLICATION_ID)
                connection.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
        if not readonly and self.path.exists():
            os.chmod(str(self.path), 0o600)
        return connection

    @staticmethod
    def _event(row: sqlite3.Row) -> Dict[str, Any]:
        value = json.loads(row["event_json"])
        validate_card_event(value)
        return value

    def _plan(self, connection: sqlite3.Connection, records: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        planned: List[Dict[str, Any]] = []
        sequence = int(
            connection.execute(
                "SELECT coalesce(max(origin_sequence),0) FROM card_outbox"
            ).fetchone()[0]
        )
        seen = set()
        sorted_records = sorted(records, key=lambda item: str(item.get("candidate_code", "")))
        for record in sorted_records:
            code = str(record.get("candidate_code", "")).strip().upper()
            if not code or code in seen:
                raise CardPlaneOutboxError("Card-plane source catalog is invalid")
            seen.add(code)
            # Revision one is sufficient to recover the canonical identity.
            preview = build_card_event(record, origin_sequence=1, revision=1)
            card_id = preview["card_id"]
            current_digest = source_digest(record)
            head = connection.execute(
                "SELECT * FROM source_heads WHERE card_id=?", (card_id,)
            ).fetchone()
            if head is not None and head["source_digest"] == current_digest:
                existing = connection.execute(
                    "SELECT * FROM card_outbox WHERE event_id=?", (head["last_event_id"],)
                ).fetchone()
                if existing is None:
                    raise CardPlaneOutboxError("Card-plane source head has no immutable event")
                event = self._event(existing)
            else:
                revision = 1 if head is None else int(head["revision"]) + 1
                previous_event_digest = None
                causation_id = None
                if head is not None:
                    previous = connection.execute(
                        "SELECT * FROM card_outbox WHERE event_id=?", (head["last_event_id"],)
                    ).fetchone()
                    if previous is None:
                        raise CardPlaneOutboxError("Card-plane source head has no immutable event")
                    previous_event_digest = previous["event_digest"]
                    causation_id = previous["event_id"]
                sequence += 1
                event = build_card_event(
                    record,
                    origin_sequence=sequence,
                    revision=revision,
                    previous_event_digest=previous_event_digest,
                    causation_id=causation_id,
                )
            planned.append(
                {
                    "candidate_code": code,
                    "source_digest": current_digest,
                    "event": event,
                }
            )
        return planned

    def plan(self, records: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        connection = self._connect(readonly=True)
        try:
            return self._plan(connection, records)
        finally:
            connection.close()

    @staticmethod
    def _replay(
        connection: sqlite3.Connection,
        key: str,
        operation: str,
        request_digest: str,
    ) -> Optional[Dict[str, Any]]:
        row = connection.execute(
            "SELECT * FROM idempotency_results WHERE idempotency_key=?", (key,)
        ).fetchone()
        if row is None:
            return None
        if row["operation"] != operation or row["request_digest"] != request_digest:
            raise CardPlaneOutboxError("Card-plane idempotency key conflicts with an earlier request")
        result = json.loads(row["result_json"])
        result["idempotent"] = True
        return result

    @staticmethod
    def _store_result(
        connection: sqlite3.Connection,
        key: str,
        operation: str,
        request_digest: str,
        result: Mapping[str, Any],
    ) -> None:
        connection.execute(
            "INSERT INTO idempotency_results(idempotency_key,operation,request_digest,result_json,created_at) VALUES(?,?,?,?,?)",
            (key, operation, request_digest, canonical_json(result), utc_now()),
        )

    def stage(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        key = str(idempotency_key or "")
        if not key:
            raise CardPlaneOutboxError("Card-plane stage requires an idempotency key")
        request_digest = digest(
            [{"candidate_code": row.get("candidate_code"), "source_digest": source_digest(row)} for row in records]
        )
        if not self.path.is_file():
            self._initialize()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            replay = self._replay(connection, key, "stage", request_digest)
            if replay is not None:
                connection.commit()
                return replay
            planned = self._plan(connection, records)
            staged = 0
            reused = 0
            for item in planned:
                event = item["event"]
                existing = connection.execute(
                    "SELECT event_digest,event_json FROM card_outbox WHERE event_id=?",
                    (event["event_id"],),
                ).fetchone()
                raw = canonical_json(event)
                if existing is not None:
                    if existing["event_digest"] != event["digests"]["event"] or existing["event_json"] != raw:
                        raise CardPlaneOutboxError("Card-plane event identity collision")
                    reused += 1
                else:
                    connection.execute(
                        "INSERT INTO card_outbox(event_id,origin_sequence,card_id,candidate_code,revision,source_digest,event_digest,event_json,staged_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            event["event_id"],
                            event["origin"]["sequence"],
                            event["card_id"],
                            item["candidate_code"],
                            event["revision"]["resulting"],
                            item["source_digest"],
                            event["digests"]["event"],
                            raw,
                            utc_now(),
                        ),
                    )
                    staged += 1
                connection.execute(
                    "INSERT INTO source_heads(card_id,candidate_code,revision,source_digest,last_event_id,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET candidate_code=excluded.candidate_code,revision=excluded.revision,source_digest=excluded.source_digest,last_event_id=excluded.last_event_id,updated_at=excluded.updated_at",
                    (
                        event["card_id"],
                        item["candidate_code"],
                        event["revision"]["resulting"],
                        item["source_digest"],
                        event["event_id"],
                        utc_now(),
                    ),
                )
            acknowledged = sum(
                1
                for item in planned
                if connection.execute(
                    "SELECT 1 FROM card_receipts WHERE event_id=?",
                    (item["event"]["event_id"],),
                ).fetchone()
                is not None
            )
            result = {
                "ok": True,
                "status": "staged_offline_only",
                "truth_state": (
                    "acknowledged"
                    if planned and acknowledged == len(planned)
                    else "local_unacknowledged"
                ),
                "staged": staged,
                "reused": reused,
                "event_count": len(planned),
                "live_mutation": False,
                "idempotent": False,
            }
            self._store_result(connection, key, "stage", request_digest, result)
            connection.commit()
            return result
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def status(self, records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        connection = self._connect(readonly=True)
        try:
            rows: List[Dict[str, Any]] = []
            for record in sorted(records, key=lambda item: str(item.get("candidate_code", ""))):
                code = str(record.get("candidate_code", "")).strip().upper()
                preview = build_card_event(record, origin_sequence=1, revision=1)
                card_id = preview["card_id"]
                current_digest = source_digest(record)
                head = connection.execute(
                    "SELECT * FROM source_heads WHERE card_id=?", (card_id,)
                ).fetchone()
                receipt = None
                if head is None:
                    truth = "local_unacknowledged"
                    event_id = None
                    revision = 0
                else:
                    event_id = head["last_event_id"]
                    revision = int(head["revision"])
                    receipt = connection.execute(
                        "SELECT * FROM card_receipts WHERE event_id=?", (event_id,)
                    ).fetchone()
                    if head["source_digest"] != current_digest:
                        truth = "local_stale"
                    elif receipt is not None:
                        truth = "acknowledged"
                    else:
                        truth = "local_unacknowledged"
                rows.append(
                    {
                        "candidate_code": code,
                        "card_id": card_id,
                        "revision": revision,
                        "event_id": event_id,
                        "truth_state": truth,
                        "source_digest": current_digest,
                        "ledger_position": receipt["ledger_position"] if receipt is not None else None,
                    }
                )
            counts = {
                state: sum(1 for row in rows if row["truth_state"] == state)
                for state in ("local_unacknowledged", "local_stale", "acknowledged")
            }
            truth_state = (
                "local_stale"
                if counts["local_stale"]
                else "acknowledged"
                if rows and counts["acknowledged"] == len(rows)
                else "local_unacknowledged"
            )
            event_count = int(connection.execute("SELECT count(*) FROM card_outbox").fetchone()[0])
            receipt_count = int(connection.execute("SELECT count(*) FROM card_receipts").fetchone()[0])
            quarantine_count = int(connection.execute("SELECT count(*) FROM receipt_quarantine").fetchone()[0])
            return {
                "ok": True,
                "schema_version": STATUS_SCHEMA,
                "origin_node": ORIGIN_NODE,
                "truth_state": truth_state,
                "counts": counts,
                "catalog_count": len(rows),
                "event_count": event_count,
                "receipt_count": receipt_count,
                "pending_count": event_count - receipt_count,
                "quarantine_count": quarantine_count,
                "live_delivery": "not_wired_by_design",
                "anvil": "validation_only_offline",
                "receipt_authenticity": "operator_attested_not_cryptographically_verified",
                "records": rows,
            }
        finally:
            connection.close()

    @staticmethod
    def _quarantine(
        connection: sqlite3.Connection,
        receipt: Mapping[str, Any],
        reason: str,
        quarantine_id: str,
    ) -> None:
        connection.execute(
            "INSERT INTO receipt_quarantine(quarantine_id,event_id,reason,receipt_json,recorded_at) VALUES(?,?,?,?,?)",
            (
                quarantine_id,
                str(receipt.get("event_id") or "") or None,
                reason,
                canonical_json(receipt),
                utc_now(),
            ),
        )

    @classmethod
    def _reject_acknowledgement(
        cls,
        connection: sqlite3.Connection,
        receipt: Mapping[str, Any],
        *,
        key: str,
        request_digest: str,
        reason: str,
        message: str,
    ) -> None:
        quarantine_id = "urn:hapa:language:card-plane-quarantine:" + digest(
            ["acknowledge", key, request_digest]
        ).split(":", 1)[1]
        cls._quarantine(connection, receipt, reason, quarantine_id)
        cls._store_result(
            connection,
            key,
            "acknowledge",
            request_digest,
            {
                "ok": False,
                "status": "receipt_quarantined",
                "error": message,
                "quarantine_id": quarantine_id,
                "idempotent": False,
            },
        )
        connection.commit()
        raise CardPlaneOutboxError(message)

    @staticmethod
    def _validate_receipt(receipt: Mapping[str, Any], event: sqlite3.Row) -> Dict[str, Any]:
        value = dict(receipt)
        accepted_fields = {
            "schema", "ok", "outcome", "event_id", "card_id", "revision",
            "origin_ack", "overwind_watermark", "ledger_position", "receipt_id",
            "event_digest", "durable", "authoritative_backend", "http_status",
        }
        duplicate_fields = {
            "schema", "ok", "outcome", "event_id", "card_id", "revision",
            "ledger_position", "receipt_id", "durable", "authoritative_backend",
            "http_status",
        }
        expected_fields = (
            accepted_fields
            if value.get("outcome") == "accepted"
            else duplicate_fields
            if value.get("outcome") == "idempotent_duplicate"
            else set()
        )
        if set(value) != expected_fields:
            raise CardPlaneOutboxError(
                "durable receipt fields do not match its exact outcome contract"
            )
        if value.get("schema") != "hapa.card.ingress-response.v1":
            raise CardPlaneOutboxError("durable receipt schema is invalid")
        if value.get("ok") is not True or value.get("outcome") not in {
            "accepted", "idempotent_duplicate"
        }:
            raise CardPlaneOutboxError("receipt does not acknowledge an accepted event")
        if value.get("durable") is not True or value.get("authoritative_backend") != "postgres":
            raise CardPlaneOutboxError("receipt is not a durable Postgres acknowledgement")
        if value.get("event_id") != event["event_id"] or value.get("card_id") != event["card_id"]:
            raise CardPlaneOutboxError("receipt event identity does not match the outbox")
        revision = value.get("revision")
        if (
            not isinstance(revision, int)
            or isinstance(revision, bool)
            or revision < 1
            or revision != event["revision"]
        ):
            raise CardPlaneOutboxError("receipt revision does not match the outbox")
        position = value.get("ledger_position")
        if (
            not isinstance(position, int)
            or isinstance(position, bool)
            or position < 1
            or position > SIGNED_64_BIT_MAX
        ):
            raise CardPlaneOutboxError("receipt ledger position is invalid")
        if value.get("receipt_id") != "receipt:" + event["event_id"]:
            raise CardPlaneOutboxError("receipt identity is invalid")
        http_status = value.get("http_status")
        if (
            not isinstance(http_status, int)
            or isinstance(http_status, bool)
            or http_status != (201 if value["outcome"] == "accepted" else 200)
        ):
            raise CardPlaneOutboxError("receipt HTTP outcome binding is invalid")
        if value["outcome"] == "accepted":
            watermark = value.get("overwind_watermark")
            if (
                not isinstance(watermark, int)
                or isinstance(watermark, bool)
                or watermark < 1
                or watermark > SIGNED_64_BIT_MAX
                or watermark != position
            ):
                raise CardPlaneOutboxError(
                    "receipt watermark differs from its ledger position"
                )
            if value.get("event_digest") != event["event_digest"]:
                raise CardPlaneOutboxError("receipt event digest does not match the outbox")
            origin_ack = value.get("origin_ack")
            if not isinstance(origin_ack, Mapping) or set(origin_ack) != {
                "node",
                "sequence",
            }:
                raise CardPlaneOutboxError("receipt origin acknowledgement is invalid")
            origin_sequence = origin_ack.get("sequence")
            if (
                origin_ack.get("node") != ORIGIN_NODE
                or not isinstance(origin_sequence, int)
                or isinstance(origin_sequence, bool)
                or origin_sequence < 1
                or origin_sequence != event["origin_sequence"]
            ):
                raise CardPlaneOutboxError("receipt origin acknowledgement is invalid")
        return value

    def acknowledge(
        self, receipt: Mapping[str, Any], *, idempotency_key: str
    ) -> Dict[str, Any]:
        if not isinstance(receipt, Mapping):
            raise CardPlaneOutboxError("Card-plane acknowledgement requires one receipt object")
        key = str(idempotency_key or "")
        if not key:
            raise CardPlaneOutboxError("Card-plane acknowledgement requires an idempotency key")
        request_digest = digest(receipt)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            replay = self._replay(connection, key, "acknowledge", request_digest)
            if replay is not None:
                connection.commit()
                if replay.get("ok") is False:
                    raise CardPlaneOutboxError(str(replay.get("error")))
                return replay
            event_id = receipt.get("event_id")
            event = connection.execute(
                "SELECT * FROM card_outbox WHERE event_id=?", (event_id,)
            ).fetchone()
            if event is None:
                self._reject_acknowledgement(
                    connection,
                    receipt,
                    key=key,
                    request_digest=request_digest,
                    reason="event_not_staged",
                    message="receipt event is not staged locally",
                )
            try:
                value = self._validate_receipt(receipt, event)
            except CardPlaneOutboxError as exc:
                self._reject_acknowledgement(
                    connection,
                    receipt,
                    key=key,
                    request_digest=request_digest,
                    reason=str(exc),
                    message=str(exc),
                )
            raw = canonical_json(value)
            receipt_digest = digest(value)
            existing = connection.execute(
                "SELECT * FROM card_receipts WHERE event_id=?", (event_id,)
            ).fetchone()
            if existing is not None:
                if existing["receipt_digest"] != receipt_digest:
                    self._reject_acknowledgement(
                        connection,
                        receipt,
                        key=key,
                        request_digest=request_digest,
                        reason="conflicting_durable_receipt",
                        message="conflicting durable receipt was quarantined",
                    )
                result = {
                    "ok": True,
                    "status": "acknowledged",
                    "truth_state": "acknowledged",
                    "event_id": event_id,
                    "receipt_id": value["receipt_id"],
                    "ledger_position": value["ledger_position"],
                    "idempotent": True,
                }
            else:
                try:
                    connection.execute(
                        "INSERT INTO card_receipts(receipt_id,event_id,card_id,revision,ledger_position,receipt_digest,receipt_json,acknowledged_at) VALUES(?,?,?,?,?,?,?,?)",
                        (
                            value["receipt_id"],
                            event_id,
                            event["card_id"],
                            event["revision"],
                            value["ledger_position"],
                            receipt_digest,
                            raw,
                            utc_now(),
                        ),
                    )
                except sqlite3.IntegrityError:
                    self._reject_acknowledgement(
                        connection,
                        receipt,
                        key=key,
                        request_digest=request_digest,
                        reason="durable_receipt_identity_conflict",
                        message="durable receipt identity conflicts with local history",
                    )
                result = {
                    "ok": True,
                    "status": "acknowledged",
                    "truth_state": "acknowledged",
                    "event_id": event_id,
                    "receipt_id": value["receipt_id"],
                    "ledger_position": value["ledger_position"],
                    "idempotent": False,
                }
            self._store_result(connection, key, "acknowledge", request_digest, result)
            connection.commit()
            return result
        except CardPlaneOutboxError:
            if connection.in_transaction:
                connection.rollback()
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def validate_acknowledgement(self, receipt: Mapping[str, Any]) -> Dict[str, Any]:
        """Validate one receipt against staged history without writing or quarantining."""

        if not isinstance(receipt, Mapping):
            raise CardPlaneOutboxError(
                "Card-plane acknowledgement requires one receipt object"
            )
        connection = self._connect(readonly=True)
        try:
            event_id = receipt.get("event_id")
            event = connection.execute(
                "SELECT * FROM card_outbox WHERE event_id=?", (event_id,)
            ).fetchone()
            if event is None:
                raise CardPlaneOutboxError("receipt event is not staged locally")
            value = self._validate_receipt(receipt, event)
            return {
                "ok": True,
                "status": "durable_receipt_validated_only",
                "truth_state": "local_unacknowledged",
                "event_id": event_id,
                "receipt_id": value["receipt_id"],
                "ledger_position": value["ledger_position"],
                "live_mutation": False,
                "dry_run": True,
            }
        finally:
            connection.close()
