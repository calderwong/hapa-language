"""Private practice evidence, reversible credit, and aggregate lesson feedback."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_number,
    require_string,
    require_unique_strings,
    validate_extensions,
)
from ..storage import scan_public_payload


LEARNER_EVENT_SCHEMA = "hapa.language.practice-evidence.v2"
CORE_MASTERY_DIMENSIONS = (
    "recognition",
    "production",
    "conceptual_interpretation",
    "confidence",
)
MASTERY_DIMENSIONS = frozenset(
    CORE_MASTERY_DIMENSIONS
    + (
        "pronunciation",
        "cultural_nuance",
        "gesture_observation",
        "gesture_interpretation",
        "gesture_imitation",
        "gesture_context_production",
        "retention",
        "teach_back",
    )
)
TRAJECTORY_STAGE_ORDER = (
    "initial_interpretation",
    "confidence",
    "attempt",
    "error_or_hesitation",
    "intervention",
    "revised_interpretation",
    "novel_application",
    "delayed_recall",
    "spontaneous_use",
)
TRAJECTORY_STAGES = frozenset(TRAJECTORY_STAGE_ORDER)
CREDIT_KINDS = frozenset({"learning", "teaching", "discovery"})
EVIDENCE_SOURCES = frozenset(
    {
        "unobserved",
        "self_report",
        "learner_action",
        "coded_lesson_observation",
        "direct_observation",
        "delayed_recall",
        "verified_retest",
    }
)
CREDIT_ELIGIBLE_ATTESTATION_SOURCES = frozenset(EVIDENCE_SOURCES - {"unobserved", "self_report"})
RESPONSE_MODES = frozenset({"none", "selection", "typed", "spoken", "signed", "gesture", "mixed"})
ATTEMPT_OUTCOMES = frozenset({"not_observed", "skipped", "incorrect", "partial", "successful"})
RETENTION_POLICIES = frozenset({"local_until_deleted", "delete_after"})
WITHDRAWAL_STATES = frozenset({"active", "withdrawn", "deletion_requested", "deleted"})
CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9._:/-]{1,200}$")


def _exact(value: Any, fields: set[str], path: str) -> Mapping[str, Any]:
    item = require_mapping(value, path)
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    return item


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        fail("type", path, "must be boolean")
    return value


def _nullable_string(value: Any, path: str) -> Optional[str]:
    return None if value is None else require_string(value, path)


def _timestamp(value: Any, path: str, *, nullable: bool = False) -> Optional[str]:
    if value is None and nullable:
        return None
    result = require_string(value, path)
    if len(result) > 64:
        fail("timestamp", path, "must be at most 64 characters")
    return result


def _identifier(value: Any, path: str) -> str:
    result = require_string(value, path)
    if not IDENTIFIER_PATTERN.fullmatch(result):
        fail("identifier", path, "must use bounded safe identifier characters")
    return result


def _code(value: Any, path: str) -> str:
    result = require_string(value, path)
    if not CODE_PATTERN.fullmatch(result):
        fail("coded_evidence", path, "must be a bounded lower-case evidence code")
    return result


def _coded_list(value: Any, path: str) -> List[str]:
    rows = require_list(value, path)
    if len(rows) > 64:
        fail("max_items", path, "must contain at most 64 coded entries")
    result = [_code(row, "%s[%d]" % (path, index)) for index, row in enumerate(rows)]
    if len(result) != len(set(result)):
        fail("unique", path, "must not repeat coded entries")
    return result


def _finite_json(value: Any, path: str, *, maximum_bytes: int) -> Any:
    try:
        rendered = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        fail("finite_json", path, "must contain only finite JSON values")
        raise AssertionError from exc
    if len(rendered.encode("utf-8")) > maximum_bytes:
        fail("max_size", path, "exceeds the private evidence size limit")
    return copy.deepcopy(value)


def _mastery(value: Any, path: str = "$.mastery") -> Dict[str, Dict[str, Any]]:
    mastery = require_mapping(value, path)
    if any(not isinstance(name, str) for name in mastery):
        fail("mastery_dimension", path, "dimension names must be strings")
    missing = sorted(set(CORE_MASTERY_DIMENSIONS) - set(mastery))
    if missing:
        fail("required", path, "missing core dimensions: " + ", ".join(missing))
    unknown = sorted(set(mastery) - MASTERY_DIMENSIONS)
    if unknown:
        fail("mastery_dimension", path, "unsupported dimensions: " + ", ".join(unknown))
    normalized: Dict[str, Dict[str, Any]] = {}
    fields = {
        "value",
        "evidence_strength",
        "evidence_source",
        "uncertainty",
        "source_stage",
        "observed",
        "mastery_claimed",
    }
    for dimension in sorted(mastery):
        row_path = "%s.%s" % (path, dimension)
        row = _exact(mastery[dimension], fields, row_path)
        observed = _boolean(row["observed"], row_path + ".observed")
        source = require_string(row["evidence_source"], row_path + ".evidence_source")
        if source not in EVIDENCE_SOURCES:
            fail("evidence_source", row_path + ".evidence_source", "is unsupported")
        source_stage = _nullable_string(row["source_stage"], row_path + ".source_stage")
        if source_stage is not None and source_stage not in TRAJECTORY_STAGES:
            fail("trajectory_stage", row_path + ".source_stage", "is unsupported")
        if row["mastery_claimed"] is not False:
            fail("mastery_claim", row_path + ".mastery_claimed", "must remain false")
        strength = require_number(row["evidence_strength"], row_path + ".evidence_strength")
        uncertainty = require_number(row["uncertainty"], row_path + ".uncertainty")
        if not math.isfinite(strength) or not math.isfinite(uncertainty):
            fail("finite", row_path, "evidence strength and uncertainty must be finite")
        if observed:
            if row["value"] is None:
                fail("observed_value", row_path + ".value", "observed evidence requires a value")
            if source_stage is None:
                fail("trajectory_stage", row_path + ".source_stage", "observed evidence requires a trajectory stage")
            number = require_number(row["value"], row_path + ".value")
            if not math.isfinite(number):
                fail("finite", row_path + ".value", "must be finite")
            if strength <= 0 or source == "unobserved":
                fail("observed_evidence", row_path, "observed evidence requires strength and a source")
        else:
            if row["value"] is not None or strength != 0 or source != "unobserved":
                fail("unobserved_evidence", row_path, "unobserved evidence must be null, zero-strength, and unobserved")
            number = None
        normalized[dimension] = {
            "value": number,
            "evidence_strength": strength,
            "evidence_source": source,
            "uncertainty": uncertainty,
            "source_stage": source_stage,
            "observed": observed,
            "mastery_claimed": False,
        }
    return normalized


def validate_learner_event(value: Any) -> Dict[str, Any]:
    """Validate one private learner-owned attempt without interpreting raw content."""

    fields = {
        "schema_version",
        "event_id",
        "learner_id",
        "card_id",
        "lesson_id",
        "lesson_version",
        "stage",
        "observed_at",
        "attempt",
        "feedback",
        "mastery",
        "private_evidence",
        "consent",
        "retention",
        "privacy_class",
        "export_class",
        "extensions",
    }
    event = _exact(value, fields, "$")
    if event["schema_version"] != LEARNER_EVENT_SCHEMA:
        fail("schema_version", "$.schema_version", "must use the accountable practice evidence schema")
    stage = require_string(event["stage"], "$.stage")
    if stage not in TRAJECTORY_STAGES:
        fail("trajectory_stage", "$.stage", "must retain a documented learning trajectory stage")

    attempt_fields = {"cue_id", "response_mode", "response_present", "intervention", "outcome"}
    attempt = _exact(event["attempt"], attempt_fields, "$.attempt")
    response_mode = require_string(attempt["response_mode"], "$.attempt.response_mode")
    if response_mode not in RESPONSE_MODES:
        fail("response_mode", "$.attempt.response_mode", "is unsupported")
    outcome = require_string(attempt["outcome"], "$.attempt.outcome")
    if outcome not in ATTEMPT_OUTCOMES:
        fail("attempt_outcome", "$.attempt.outcome", "is unsupported")
    response_present = _boolean(attempt["response_present"], "$.attempt.response_present")
    if response_present == (response_mode == "none"):
        fail("response_mode", "$.attempt", "response mode must agree with response presence")
    if not response_present and outcome in {"partial", "successful"}:
        fail("attempt_outcome", "$.attempt.outcome", "requires a coded response")
    intervention = _exact(attempt["intervention"], {"kind", "applied"}, "$.attempt.intervention")
    intervention_kind = _code(intervention["kind"], "$.attempt.intervention.kind")
    intervention_applied = _boolean(intervention["applied"], "$.attempt.intervention.applied")
    if intervention_applied != (intervention_kind != "none"):
        fail("intervention", "$.attempt.intervention", "intervention code must agree with applied state")

    feedback = _exact(event["feedback"], {"codes", "form_errors", "concept_errors"}, "$.feedback")
    normalized_feedback = {
        "codes": _coded_list(feedback["codes"], "$.feedback.codes"),
        "form_errors": _coded_list(feedback["form_errors"], "$.feedback.form_errors"),
        "concept_errors": _coded_list(feedback["concept_errors"], "$.feedback.concept_errors"),
    }

    consent = _exact(event["consent"], {"contribution", "aggregate_research"}, "$.consent")
    normalized_consent: Dict[str, Any] = {}
    for purpose in ("contribution", "aggregate_research"):
        record_path = "$.consent." + purpose
        record = _exact(consent[purpose], {"allowed", "scope", "recorded_at", "revoked_at"}, record_path)
        allowed = _boolean(record["allowed"], record_path + ".allowed")
        scope = require_unique_strings(record["scope"], record_path + ".scope")
        if len(scope) > 32 or any(not IDENTIFIER_PATTERN.fullmatch(item) for item in scope):
            fail("consent_scope", record_path + ".scope", "must contain bounded safe scope identifiers")
        recorded_at = _timestamp(record["recorded_at"], record_path + ".recorded_at", nullable=True)
        revoked_at = _timestamp(record["revoked_at"], record_path + ".revoked_at", nullable=True)
        if allowed and (not scope or recorded_at is None or revoked_at is not None):
            fail("consent_state", record_path, "active consent requires scope, decision time, and no revocation")
        if revoked_at is not None and (allowed or recorded_at is None):
            fail("consent_state", record_path, "revoked consent must retain its decision time and be disallowed")
        normalized_consent[purpose] = {
            "allowed": allowed,
            "scope": scope,
            "recorded_at": recorded_at,
            "revoked_at": revoked_at,
        }

    retention = _exact(event["retention"], {"policy", "delete_after", "withdrawal_state"}, "$.retention")
    policy = require_string(retention["policy"], "$.retention.policy")
    withdrawal = require_string(retention["withdrawal_state"], "$.retention.withdrawal_state")
    if policy not in RETENTION_POLICIES:
        fail("retention_policy", "$.retention.policy", "is unsupported")
    if withdrawal not in WITHDRAWAL_STATES:
        fail("withdrawal_state", "$.retention.withdrawal_state", "is unsupported")
    delete_after = _timestamp(retention["delete_after"], "$.retention.delete_after", nullable=True)
    if policy == "delete_after" and delete_after is None:
        fail("retention_policy", "$.retention.delete_after", "is required by delete_after policy")
    if policy != "delete_after" and delete_after is not None:
        fail("retention_policy", "$.retention.delete_after", "is only valid with delete_after policy")
    private_evidence = dict(require_mapping(event["private_evidence"], "$.private_evidence"))
    if withdrawal == "deleted" and private_evidence:
        fail("retention_state", "$.private_evidence", "deleted evidence cannot retain private content")
    if event["privacy_class"] != "private_learner":
        fail("private_custody", "$.privacy_class", "learner evidence must remain private learner data")
    if event["export_class"] not in {"never", "private_backup"}:
        fail("private_export", "$.export_class", "raw learner events cannot enter public export")
    lesson_version = require_string(event["lesson_version"], "$.lesson_version")
    if len(lesson_version) > 128:
        fail("lesson_version", "$.lesson_version", "must be at most 128 characters")

    return {
        "schema_version": LEARNER_EVENT_SCHEMA,
        "event_id": _identifier(event["event_id"], "$.event_id"),
        "learner_id": _identifier(event["learner_id"], "$.learner_id"),
        "card_id": _identifier(event["card_id"], "$.card_id"),
        "lesson_id": None if event["lesson_id"] is None else _identifier(event["lesson_id"], "$.lesson_id"),
        "lesson_version": lesson_version,
        "stage": stage,
        "observed_at": _timestamp(event["observed_at"], "$.observed_at"),
        "attempt": {
            "cue_id": _code(attempt["cue_id"], "$.attempt.cue_id"),
            "response_mode": response_mode,
            "response_present": response_present,
            "intervention": {"kind": intervention_kind, "applied": intervention_applied},
            "outcome": outcome,
        },
        "feedback": normalized_feedback,
        "mastery": _mastery(event["mastery"]),
        "private_evidence": _finite_json(
            private_evidence,
            "$.private_evidence",
            maximum_bytes=65536,
        ),
        "consent": normalized_consent,
        "retention": {"policy": policy, "delete_after": delete_after, "withdrawal_state": withdrawal},
        "privacy_class": "private_learner",
        "export_class": event["export_class"],
        "extensions": validate_extensions(event["extensions"], "$.extensions"),
    }


def apply_credit_events(events: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Derive separate evidence ledgers; duplicates and invalid reversals earn nothing."""

    rows: List[Dict[str, Any]] = []
    ignored: List[Dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    fields = {"event_id", "idempotency_key", "kind", "delta", "evidence_ids", "reversal_of", "verified", "in_scope"}
    for index, raw in enumerate(events):
        path = "$[%d]" % index
        event = _exact(raw, fields, path)
        event_id = _identifier(event["event_id"], path + ".event_id")
        key = _identifier(event["idempotency_key"], path + ".idempotency_key")
        kind = require_string(event["kind"], path + ".kind")
        if kind not in CREDIT_KINDS:
            fail("credit_kind", path + ".kind", "must keep learning, teaching, and discovery distinct")
        delta = event["delta"]
        if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not math.isfinite(float(delta)):
            fail("credit_delta", path + ".delta", "must be finite numeric credit")
        if abs(float(delta)) > 100:
            fail("credit_delta", path + ".delta", "must stay within the bounded receipt range")
        if not isinstance(event["verified"], bool) or not isinstance(event["in_scope"], bool):
            fail("credit_verification", path, "verified and in_scope must be boolean")
        normalized = {
            "event_id": event_id,
            "idempotency_key": key,
            "kind": kind,
            "delta": float(delta),
            "evidence_ids": require_unique_strings(event["evidence_ids"], path + ".evidence_ids"),
            "reversal_of": None if event["reversal_of"] is None else _identifier(event["reversal_of"], path + ".reversal_of"),
            "verified": event["verified"],
            "in_scope": event["in_scope"],
        }
        if event_id in seen_ids:
            ignored.append({"event_id": event_id, "reason": "duplicate_event_id"})
            continue
        if key in seen_keys:
            ignored.append({"event_id": event_id, "reason": "duplicate_idempotency_key"})
            continue
        seen_ids.add(event_id)
        seen_keys.add(key)
        rows.append(normalized)

    totals = {kind: 0.0 for kind in CREDIT_KINDS}
    accepted_by_id: Dict[str, Dict[str, Any]] = {}
    accepted: List[Dict[str, Any]] = []
    for row in [item for item in rows if item["reversal_of"] is None]:
        valid = row["verified"] and row["in_scope"] and bool(row["evidence_ids"]) and row["delta"] >= 0
        if not valid:
            ignored.append({"event_id": row["event_id"], "reason": "unverified_out_of_scope_or_invalid_credit"})
            continue
        public_row = {key: row[key] for key in ("event_id", "kind", "delta", "evidence_ids", "reversal_of")}
        accepted_by_id[row["event_id"]] = public_row
        accepted.append(public_row)
        totals[row["kind"]] += row["delta"]

    reversed_ids: set[str] = set()
    for row in [item for item in rows if item["reversal_of"] is not None]:
        original = accepted_by_id.get(str(row["reversal_of"]))
        valid = (
            row["verified"]
            and row["in_scope"]
            and bool(row["evidence_ids"])
            and original is not None
            and original["kind"] == row["kind"]
            and row["delta"] == -float(original["delta"])
            and original["event_id"] not in reversed_ids
        )
        if not valid:
            reason = "duplicate_reversal" if original is not None and original["event_id"] in reversed_ids else "unverified_out_of_scope_or_invalid_reversal"
            ignored.append({"event_id": row["event_id"], "reason": reason})
            continue
        public_row = {key: row[key] for key in ("event_id", "kind", "delta", "evidence_ids", "reversal_of")}
        accepted.append(public_row)
        reversed_ids.add(original["event_id"])
        totals[row["kind"]] += row["delta"]

    return {
        "totals": {key: round(value, 4) for key, value in totals.items()},
        "accepted": accepted,
        "ignored": ignored,
    }


def derive_aggregate_evidence(events: Sequence[Mapping[str, Any]], *, minimum_cohort: int = 5) -> Dict[str, Any]:
    validated = [validate_learner_event(event) for event in events]
    learners = {event["learner_id"] for event in validated}
    if len(learners) < minimum_cohort:
        fail("cohort_safety", "$", "aggregate cohort is too small")
    if len({event["card_id"] for event in validated}) != 1 or len({event["lesson_version"] for event in validated}) != 1:
        fail("aggregate_scope", "$", "aggregate evidence must share one Card and lesson version")
    for event in validated:
        consent = event["consent"]["aggregate_research"]
        if consent["allowed"] is not True or consent.get("revoked_at"):
            fail("aggregate_consent", event["event_id"], "separate active aggregate consent is required")
    dimensions: Dict[str, List[float]] = {}
    for event in validated:
        for name, row in event["mastery"].items():
            if row["observed"] and row["value"] is not None:
                dimensions.setdefault(name, []).append(float(row["value"]))
    means = {name: round(sum(values) / len(values), 4) for name, values in sorted(dimensions.items()) if values}
    source_digest = hashlib.sha256(json.dumps(sorted(event["event_id"] for event in validated), separators=(",", ":")).encode()).hexdigest()
    result = {
        "schema_version": "hapa.language.aggregate-evidence.v1",
        "cohort_size": len(learners),
        "card_id": validated[0]["card_id"],
        "lesson_version": validated[0]["lesson_version"],
        "dimension_means": means,
        "source_event_set_digest": source_digest,
        "excluded_private_fields": ["learner_id", "private_evidence", "attempt", "feedback", "raw_attempt", "raw_transcript", "raw_audio", "raw_video"],
        "consent": {"allowed": True, "cohort_safe": True},
        "claim_class": "teaching_effectiveness_candidate",
    }
    if scan_public_payload(result):
        fail("aggregate_leak", "$", "aggregate result contains a prohibited field")
    return result


def propose_lesson_revision(proposal_id: str, baseline_version: str, candidate_version: str, aggregate: Mapping[str, Any], author_id: str) -> Dict[str, Any]:
    if aggregate.get("claim_class") != "teaching_effectiveness_candidate" or aggregate.get("consent", {}).get("cohort_safe") is not True:
        fail("aggregate_evidence", "$.aggregate", "a cohort-safe teaching-effectiveness candidate is required")
    return {"proposal_id": require_string(proposal_id, "$.proposal_id"), "baseline_version": require_string(baseline_version, "$.baseline_version"), "candidate_version": require_string(candidate_version, "$.candidate_version"), "aggregate": copy.deepcopy(dict(aggregate)), "author_id": require_string(author_id, "$.author_id"), "status": "proposed", "review": None}


def review_lesson_revision(proposal: Mapping[str, Any], reviewer_id: str, decision: str, note: str) -> Dict[str, Any]:
    result = copy.deepcopy(dict(proposal))
    if result.get("status") != "proposed":
        fail("lesson_review", "$.status", "only a proposed revision can be reviewed")
    if reviewer_id == result.get("author_id"):
        fail("lesson_self_approval", "$.reviewer_id", "lesson author cannot approve aggregate-derived revision")
    if decision not in {"accept", "revise", "reject"}:
        fail("lesson_review", "$.decision", "unsupported review decision")
    result["status"] = {"accept": "reviewed_accepted", "revise": "revision_requested", "reject": "rejected"}[decision]
    result["review"] = {"reviewer_id": require_string(reviewer_id, "$.reviewer_id"), "decision": decision, "note": require_string(note, "$.note")}
    return result


def select_lesson_version(baseline_version: str, reviewed_proposals: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    accepted = sorted((item for item in reviewed_proposals if item.get("status") == "reviewed_accepted"), key=lambda item: (item.get("candidate_version", ""), item.get("proposal_id", "")))
    if not accepted:
        return {"version": baseline_version, "reason": "baseline_no_reviewed_aggregate_revision", "proposal_id": None}
    chosen = accepted[-1]
    return {"version": chosen["candidate_version"], "reason": "reviewed_consent_safe_aggregate_revision", "proposal_id": chosen["proposal_id"], "baseline_available": baseline_version}
