"""Append-only, local-private curator decisions for expression opportunities.

The event ledger is the authority.  ``CorpusStore`` contains only the current
compare-and-set projection, so a projection can be rebuilt without rewriting
or erasing curator history.  This module deliberately cannot create Cards,
accept teaching knowledge, or publish an opportunity.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .corpus import CorpusError, CorpusStore
from .events import GENESIS_DIGEST, canonical_json, create_event, validate_event
from .storage import Storage, StorageError


ACTION_SCHEMA = "hapa.language.opportunity-triage.v1"
AUDIT_SCHEMA = "hapa.language.opportunity-triage-audit.v1"
REBUILD_SCHEMA = "hapa.language.opportunity-triage-rebuild.v1"
EVENT_TYPE = "opportunity.curator_decision_recorded"
AGGREGATE_TYPE = "opportunity_triage"
PROJECTION_TYPE = "opportunity_triage"

ACTIONS: Tuple[str, ...] = (
    "needs_evidence",
    "shortlist",
    "defer",
    "reject",
    "route_data_repair",
    "mark_card_candidate",
    "supersede",
)

ACTION_TRIAGE_STATUS = {
    "needs_evidence": "evidence_pending",
    "shortlist": "bilingual_review_required",
    "defer": "deferred",
    "reject": "rejected",
    "route_data_repair": "data_repair",
    "mark_card_candidate": "card_candidate_ready",
    "supersede": "superseded",
}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class OpportunityRegistryError(RuntimeError):
    """Stable failure at the curator-decision boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__("%s: %s" % (code, message))
        self.code = code


def _fail(code: str, message: str) -> None:
    raise OpportunityRegistryError(code, message)


def _digest(value: Any) -> str:
    try:
        encoded = canonical_json(value).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise OpportunityRegistryError(
            "canonical_json", "value must contain finite UTF-8 JSON"
        ) from exc
    return hashlib.sha256(encoded).hexdigest()


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        _fail("invalid_%s" % field, "%s must be a portable Hapa identifier" % field)
    return value


def _positive_int(value: Any, field: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        _fail("invalid_%s" % field, "%s must be an integer >= %d" % (field, minimum))
    return value


def _timestamp(value: Any) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        _fail("invalid_occurred_at", "occurred_at must be a UTC date-time ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise OpportunityRegistryError(
            "invalid_occurred_at", "occurred_at must be an ISO-8601 UTC date-time"
        ) from exc
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        _fail("invalid_occurred_at", "occurred_at must be UTC")
    return value


def _unique_ids(value: Any, field: str) -> List[str]:
    if not isinstance(value, list):
        _fail("invalid_%s" % field, "%s must be an array" % field)
    result = [_text(item, field) for item in value]
    if len(result) != len(set(result)):
        _fail("invalid_%s" % field, "%s must not contain duplicates" % field)
    return sorted(result)


def validate_triage_action(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and canonicalize the closed local curator-action contract."""

    if not isinstance(value, Mapping):
        _fail("invalid_action", "triage action must be an object")
    fields = {
        "schema_version",
        "action_id",
        "opportunity_id",
        "sequence",
        "expected_version",
        "idempotency_key",
        "occurred_at",
        "actor_id",
        "action",
        "reason_code",
        "evidence_ids",
        "privacy_class",
        "export_class",
        "publication_side_effect",
        "accepted_for_teaching",
        "extensions",
    }
    missing = sorted(fields - set(value))
    extra = sorted(set(value) - fields)
    if missing:
        _fail("action_required", "missing fields: %s" % ", ".join(missing))
    if extra:
        _fail("action_unknown_field", "unknown fields: %s" % ", ".join(extra))
    if value["schema_version"] != ACTION_SCHEMA:
        _fail("action_schema", "unsupported action schema")
    action = value["action"]
    if action not in ACTIONS:
        _fail("invalid_action_name", "unsupported curator action")
    sequence = _positive_int(value["sequence"], "sequence")
    expected = _positive_int(value["expected_version"], "expected_version", allow_zero=True)
    if sequence != expected + 1:
        _fail("sequence_cas", "sequence must equal expected_version + 1")
    evidence_ids = _unique_ids(value["evidence_ids"], "evidence_ids")
    if action in {"shortlist", "mark_card_candidate"} and not evidence_ids:
        _fail("evidence_required", "%s requires at least one evidence ID" % action)
    if value["privacy_class"] != "local_private" or value["export_class"] != "never":
        _fail("custody", "curator decisions must be local_private and export-never")
    if value["publication_side_effect"] is not False:
        _fail("publication_boundary", "curator action cannot publish")
    if value["accepted_for_teaching"] is not False:
        _fail("teaching_boundary", "curator action cannot accept teaching knowledge")
    extensions = value["extensions"]
    if not isinstance(extensions, Mapping):
        _fail("invalid_extensions", "extensions must be an object")
    # Canonicalization here also rejects NaN, invalid UTF-8, and non-JSON data.
    canonical_extensions = json.loads(canonical_json(dict(extensions)))
    return {
        "schema_version": ACTION_SCHEMA,
        "action_id": _text(value["action_id"], "action_id"),
        "opportunity_id": _text(value["opportunity_id"], "opportunity_id"),
        "sequence": sequence,
        "expected_version": expected,
        "idempotency_key": _text(value["idempotency_key"], "idempotency_key"),
        "occurred_at": _timestamp(value["occurred_at"]),
        "actor_id": _text(value["actor_id"], "actor_id"),
        "action": str(action),
        "reason_code": _text(value["reason_code"], "reason_code"),
        "evidence_ids": evidence_ids,
        "privacy_class": "local_private",
        "export_class": "never",
        "publication_side_effect": False,
        "accepted_for_teaching": False,
        "extensions": canonical_extensions,
    }


def stable_action_id(opportunity_id: str, idempotency_key: str) -> str:
    """Return the deterministic action ID recommended for UI/API/CLI callers."""

    opportunity = _text(opportunity_id, "opportunity_id")
    key = _text(idempotency_key, "idempotency_key")
    return "opportunity-triage-action:sha256:" + _digest([opportunity, key])


def _event_id(action: Mapping[str, Any]) -> str:
    return "urn:hapa:language:event:opportunity-triage:sha256:" + _digest(
        [action["opportunity_id"], action["idempotency_key"]]
    )


def _feed_id(opportunity_id: str) -> str:
    return "urn:hapa:language:feed:opportunity-triage:sha256:" + _digest(opportunity_id)


def _projection_id(opportunity_id: str) -> str:
    return "urn:hapa:language:projection:opportunity-triage:sha256:" + _digest(
        opportunity_id
    )


def _decision_state(action: Mapping[str, Any], event_id: str) -> Dict[str, Any]:
    decision_sha256 = _digest(action)
    return {
        "opportunity_id": action["opportunity_id"],
        "decision_event_id": event_id,
        "decision_version": action["sequence"],
        "triage_status": ACTION_TRIAGE_STATUS[str(action["action"])],
        "decision_sha256": decision_sha256,
        "action": action["action"],
        "reason_code": action["reason_code"],
        "actor_id": action["actor_id"],
        "evidence_ids": list(action["evidence_ids"]),
        "privacy_class": "local_private",
        "export_class": "never",
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_side_effect": False,
    }


class OpportunityDecisionRegistry:
    """Coordinate the authoritative Storage ledger and disposable corpus view."""

    def __init__(self, storage: Storage, corpus: CorpusStore) -> None:
        self.storage = storage
        self.corpus = corpus

    @staticmethod
    def _validate_registry_event(event: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        validation = validate_event(event, require_signature=False)
        if not validation.ok:
            _fail("event_integrity", ";".join(validation.errors))
        if (
            event.get("event_type") != EVENT_TYPE
            or event.get("aggregate_type") != AGGREGATE_TYPE
            or event.get("privacy_class") != "local_private"
            or event.get("export_class") != "never"
        ):
            _fail("event_contract", "event type, aggregate, or custody does not match")
        payload = event.get("payload")
        if not isinstance(payload, Mapping) or set(payload) != {"action", "projection"}:
            _fail("event_payload", "registry payload must contain only action and projection")
        action = validate_triage_action(payload["action"])
        if event.get("event_id") != _event_id(action):
            _fail("event_identity", "event ID does not bind the idempotency key")
        if event.get("aggregate_id") != action["opportunity_id"]:
            _fail("event_identity", "aggregate ID does not bind the opportunity")
        if event.get("aggregate_version") != action["sequence"]:
            _fail("event_version", "aggregate version does not bind action sequence")
        if event.get("feed_id") != _feed_id(action["opportunity_id"]):
            _fail("event_feed", "event is on the wrong opportunity feed")
        if event.get("feed_sequence") != action["sequence"] - 1:
            _fail("event_sequence", "event feed sequence does not bind action sequence")
        if event.get("actor_id") != action["actor_id"] or event.get("occurred_at") != action["occurred_at"]:
            _fail("event_attribution", "event attribution differs from the action")
        projection = payload["projection"]
        if not isinstance(projection, Mapping):
            _fail("event_projection", "projection must be an object")
        state = _decision_state(action, str(event["event_id"]))
        expected_projection = {
            "object_id": _projection_id(action["opportunity_id"]),
            "object_type": PROJECTION_TYPE,
            "version": action["sequence"],
            "operation": "upsert",
            "state": state,
        }
        if dict(projection) != expected_projection:
            _fail("event_projection", "projection does not rederive from the action")
        return action, state

    def history(self, opportunity_id: str) -> List[Dict[str, Any]]:
        opportunity = _text(opportunity_id, "opportunity_id")
        events = self.storage.events("private", feed_id=_feed_id(opportunity))
        result: List[Dict[str, Any]] = []
        previous = GENESIS_DIGEST
        for index, event in enumerate(events):
            chain = validate_event(
                event,
                expected_previous_digest=previous,
                expected_sequence=index,
                require_signature=False,
            )
            if not chain.ok:
                _fail("history_chain", ";".join(chain.errors))
            action, state = self._validate_registry_event(event)
            if action["sequence"] != index + 1 or action["expected_version"] != index:
                _fail("history_sequence", "action history is not contiguous")
            result.append({"event": dict(event), "action": action, "state": state})
            previous = str(event["digest"])
        return result

    def _corpus_current(self, opportunity_id: str) -> Optional[Dict[str, Any]]:
        connection = self.corpus.connect()
        try:
            row = connection.execute(
                """
                SELECT opportunity_id,decision_event_id,decision_version,
                       triage_status,decision_sha256,privacy_class,export_class
                FROM opportunity_triage_inputs WHERE opportunity_id=?
                """,
                (opportunity_id,),
            ).fetchone()
            return None if row is None else dict(row)
        finally:
            connection.close()

    def _corpus_opportunity_ids(self) -> List[str]:
        connection = self.corpus.connect()
        try:
            return [
                str(row[0])
                for row in connection.execute(
                    "SELECT opportunity_id FROM opportunity_triage_inputs ORDER BY opportunity_id"
                )
            ]
        finally:
            connection.close()

    @staticmethod
    def _corpus_record(state: Mapping[str, Any], expected_previous: int) -> Dict[str, Any]:
        return {
            "opportunity_id": state["opportunity_id"],
            "decision_event_id": state["decision_event_id"],
            "decision_version": state["decision_version"],
            "triage_status": state["triage_status"],
            "decision_sha256": state["decision_sha256"],
            "expected_previous_version": expected_previous,
        }

    @staticmethod
    def _current_matches(current: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
        return all(
            current.get(field) == state.get(field)
            for field in (
                "opportunity_id",
                "decision_event_id",
                "decision_version",
                "triage_status",
                "decision_sha256",
                "privacy_class",
                "export_class",
            )
        )

    def record(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        """Append one decision, then project it with compare-and-set semantics.

        If the process stops after the append, an exact retry reuses the event
        and completes the corpus projection.  A stale or conflicting command is
        never rewritten into a newer version.
        """

        action = validate_triage_action(value)
        history = self.history(action["opportunity_id"])
        event_id = _event_id(action)
        existing = next(
            (item for item in history if item["event"]["event_id"] == event_id), None
        )
        if existing is not None:
            if existing["action"] != action:
                _fail("idempotency_conflict", "idempotency key was already used differently")
            event = existing["event"]
            state = existing["state"]
            append = self.storage.append_event("private", event)
        else:
            current_version = len(history)
            if action["expected_version"] != current_version:
                _fail(
                    "compare_and_set",
                    "expected_version %d does not match ledger version %d"
                    % (action["expected_version"], current_version),
                )
            previous = GENESIS_DIGEST if not history else history[-1]["event"]["digest"]
            state = _decision_state(action, event_id)
            event = create_event(
                event_type=EVENT_TYPE,
                aggregate_id=action["opportunity_id"],
                aggregate_type=AGGREGATE_TYPE,
                aggregate_version=action["sequence"],
                feed_id=_feed_id(action["opportunity_id"]),
                feed_sequence=action["sequence"] - 1,
                previous_digest=str(previous),
                actor_id=action["actor_id"],
                payload={
                    "action": action,
                    "projection": {
                        "object_id": _projection_id(action["opportunity_id"]),
                        "object_type": PROJECTION_TYPE,
                        "version": action["sequence"],
                        "operation": "upsert",
                        "state": state,
                    },
                },
                privacy_class="local_private",
                export_class="never",
                event_id=event_id,
                occurred_at=action["occurred_at"],
            )
            append = self.storage.append_event("private", event)
        if not append.accepted:
            _fail("ledger_append", append.reason or "event was not accepted")
        try:
            projected = self.corpus.put_triage_input(
                self._corpus_record(state, int(action["expected_version"]))
            )
            current_projection = self.corpus.rebuild_current_projection()
        except (CorpusError, StorageError) as exc:
            raise OpportunityRegistryError(
                "projection_pending",
                "decision is durable in the ledger but corpus projection needs replay: %s"
                % exc,
            ) from exc
        return {
            "schema_version": "hapa.language.opportunity-triage-write.v1",
            "event_id": event_id,
            "event_digest": event["digest"],
            "decision_sha256": state["decision_sha256"],
            "opportunity_id": action["opportunity_id"],
            "decision_version": action["sequence"],
            "triage_status": state["triage_status"],
            "ledger_idempotent": bool(append.idempotent),
            "projection": projected,
            "current_projection_sha256": current_projection["projection_sha256"],
            "privacy_class": "local_private",
            "export_class": "never",
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_side_effect": False,
        }

    def rebuild_projection(self, opportunity_id: Optional[str] = None) -> Dict[str, Any]:
        """Verify history, rebuild Storage views, and catch Corpus up by CAS."""

        chain = self.storage.verify_chains("private")
        if not chain["ok"]:
            _fail("ledger_tamper", "private event chain does not verify")
        registry_events = [
            event
            for event in self.storage.events("private")
            if event.get("event_type") == EVENT_TYPE
        ]
        for event in registry_events:
            self._validate_registry_event(event)
        if opportunity_id is None:
            opportunities = sorted(
                {
                    str(event["aggregate_id"])
                    for event in registry_events
                }
                | set(self._corpus_opportunity_ids())
            )
        else:
            opportunities = [_text(opportunity_id, "opportunity_id")]
        histories = {item: self.history(item) for item in opportunities}
        storage_rebuild = self.storage.rebuild_projections("private")
        applied = 0
        for item in opportunities:
            history = histories[item]
            current = self._corpus_current(item)
            start = 0
            if current is not None:
                version = int(current["decision_version"])
                if version < 1 or version > len(history):
                    _fail("projection_divergence", "corpus decision version is outside ledger history")
                expected_state = history[version - 1]["state"]
                if not self._current_matches(current, expected_state):
                    _fail("projection_divergence", "corpus projection conflicts with ledger history")
                start = version
            for entry in history[start:]:
                state = entry["state"]
                self.corpus.put_triage_input(
                    self._corpus_record(state, int(state["decision_version"]) - 1)
                )
                applied += 1
        current_projection = self.corpus.rebuild_current_projection()
        result = {
            "schema_version": REBUILD_SCHEMA,
            "opportunity_count": len(opportunities),
            "decision_count": sum(len(value) for value in histories.values()),
            "applied_count": applied,
            "storage_projection_sha256": storage_rebuild.projection_digest,
            "corpus_projection_sha256": current_projection["projection_sha256"],
            "privacy_class": "local_private",
            "export_class": "never",
        }
        result["rebuild_sha256"] = _digest(result)
        return result

    def audit(self, opportunity_id: Optional[str] = None) -> Dict[str, Any]:
        """Verify chain, event re-derivation, Storage view, and Corpus CAS view."""

        errors: List[str] = []
        chain = self.storage.verify_chains("private")
        if not chain["ok"]:
            errors.extend("ledger:%s" % item for item in chain["errors"])
        registry_events = [
            event
            for event in self.storage.events("private")
            if event.get("event_type") == EVENT_TYPE
        ]
        for event in registry_events:
            try:
                self._validate_registry_event(event)
            except OpportunityRegistryError as exc:
                errors.append("event:%s:%s" % (event.get("event_id"), exc))
        if opportunity_id is None:
            opportunities = sorted(
                {
                    str(event.get("aggregate_id"))
                    for event in registry_events
                }
                | set(self._corpus_opportunity_ids())
            )
        else:
            try:
                opportunities = [_text(opportunity_id, "opportunity_id")]
            except OpportunityRegistryError as exc:
                opportunities = []
                errors.append(str(exc))
        decisions = 0
        for item in opportunities:
            try:
                history = self.history(item)
                decisions += len(history)
                current = self._corpus_current(item)
                expected = history[-1]["state"] if history else None
                if expected is None:
                    if current is not None:
                        errors.append("orphan_corpus_projection:%s" % item)
                    continue
                if current is None or not self._current_matches(current, expected):
                    errors.append("corpus_projection_mismatch:%s" % item)
                projected = self.storage.projection("private", _projection_id(item))
                if projected is None or projected.get("state") != expected:
                    errors.append("storage_projection_mismatch:%s" % item)
                elif projected.get("source_event_id") != expected["decision_event_id"]:
                    errors.append("storage_projection_source_mismatch:%s" % item)
            except (OpportunityRegistryError, CorpusError, StorageError) as exc:
                errors.append("history:%s:%s" % (item, exc))
        result = {
            "schema_version": AUDIT_SCHEMA,
            "ok": not errors,
            "opportunity_count": len(opportunities),
            "decision_count": decisions,
            "errors": errors,
            "privacy_class": "local_private",
            "export_class": "never",
            "automatic_card_creation": False,
            "accepted_for_teaching": False,
        }
        result["audit_sha256"] = _digest(result)
        return result


__all__ = [
    "ACTION_SCHEMA",
    "ACTIONS",
    "ACTION_TRIAGE_STATUS",
    "OpportunityDecisionRegistry",
    "OpportunityRegistryError",
    "stable_action_id",
    "validate_triage_action",
]
