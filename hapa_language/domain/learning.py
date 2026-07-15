"""Private learning evidence, reversible credit, and aggregate lesson feedback."""

import copy
import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from ..contracts import fail, require_fields, require_list, require_mapping, require_number, require_string, require_unique_strings
from ..storage import scan_public_payload


MASTERY_DIMENSIONS = frozenset({"recognition", "production", "conceptual_interpretation", "pronunciation", "cultural_nuance", "gesture_observation", "gesture_interpretation", "gesture_imitation", "gesture_context_production", "confidence", "retention", "teach_back"})
TRAJECTORY_STAGES = frozenset({"initial_interpretation", "attempt", "error_or_hesitation", "intervention", "revised_interpretation", "novel_application", "delayed_recall", "spontaneous_use"})
CREDIT_KINDS = frozenset({"learning", "teaching", "discovery"})


def validate_learner_event(value: Any) -> Dict[str, Any]:
    event = require_mapping(value, "$")
    fields = {"event_id", "learner_id", "card_id", "lesson_version", "stage", "observed_at", "mastery", "form_errors", "concept_errors", "private_evidence", "consent", "retention", "export_class", "extensions"}
    require_fields(event, fields, "$")
    unknown = set(event) - fields
    if unknown:
        fail("unknown_field", "$", "unknown fields: " + ", ".join(sorted(unknown)))
    stage = require_string(event["stage"], "$.stage")
    if stage not in TRAJECTORY_STAGES:
        fail("trajectory_stage", "$.stage", "must retain a documented learning trajectory stage")
    mastery = require_mapping(event["mastery"], "$.mastery")
    normalized_mastery = {}
    for dimension, raw in mastery.items():
        if dimension not in MASTERY_DIMENSIONS:
            fail("mastery_dimension", "$.mastery." + dimension, "is unsupported")
        row = require_mapping(raw, "$.mastery." + dimension)
        require_fields(row, {"value", "evidence_strength"}, "$.mastery." + dimension)
        normalized_mastery[dimension] = {"value": require_number(row["value"], "$.mastery.%s.value" % dimension), "evidence_strength": require_number(row["evidence_strength"], "$.mastery.%s.evidence_strength" % dimension)}
    consent = require_mapping(event["consent"], "$.consent")
    require_fields(consent, {"contribution", "aggregate_research"}, "$.consent")
    for purpose in ("contribution", "aggregate_research"):
        record = require_mapping(consent[purpose], "$.consent." + purpose)
        require_fields(record, {"allowed", "scope", "recorded_at", "revoked_at"}, "$.consent." + purpose)
        if not isinstance(record["allowed"], bool):
            fail("consent", "$.consent.%s.allowed" % purpose, "must be boolean")
    retention = require_mapping(event["retention"], "$.retention")
    require_fields(retention, {"policy", "delete_after", "withdrawal_state"}, "$.retention")
    if event["export_class"] not in {"never", "private_backup"}:
        fail("private_export", "$.export_class", "raw learner events cannot enter public export")
    return {"event_id": require_string(event["event_id"], "$.event_id"), "learner_id": require_string(event["learner_id"], "$.learner_id"), "card_id": require_string(event["card_id"], "$.card_id"), "lesson_version": require_string(event["lesson_version"], "$.lesson_version"), "stage": stage, "observed_at": require_string(event["observed_at"], "$.observed_at"), "mastery": normalized_mastery, "form_errors": copy.deepcopy(require_list(event["form_errors"], "$.form_errors")), "concept_errors": copy.deepcopy(require_list(event["concept_errors"], "$.concept_errors")), "private_evidence": copy.deepcopy(dict(require_mapping(event["private_evidence"], "$.private_evidence"))), "consent": copy.deepcopy(dict(consent)), "retention": copy.deepcopy(dict(retention)), "export_class": event["export_class"], "extensions": copy.deepcopy(dict(require_mapping(event["extensions"], "$.extensions")))}


def apply_credit_events(events: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Derive three evidence ledgers; duplicates and invalid reversals earn nothing."""
    totals = {kind: 0.0 for kind in CREDIT_KINDS}
    accepted: Dict[str, Dict[str, Any]] = {}
    ignored = []
    for index, raw in enumerate(events):
        event = require_mapping(raw, "$[%d]" % index)
        require_fields(event, {"event_id", "idempotency_key", "kind", "delta", "evidence_ids", "reversal_of", "verified", "in_scope"}, "$[%d]" % index)
        event_id = require_string(event["event_id"], "$[%d].event_id" % index)
        key = require_string(event["idempotency_key"], "$[%d].idempotency_key" % index)
        if key in accepted:
            ignored.append({"event_id": event_id, "reason": "duplicate_idempotency_key"}); continue
        kind = require_string(event["kind"], "$[%d].kind" % index)
        if kind not in CREDIT_KINDS:
            fail("credit_kind", "$[%d].kind" % index, "must keep learning, teaching, and discovery distinct")
        evidence_ids = require_unique_strings(event["evidence_ids"], "$[%d].evidence_ids" % index)
        delta = event["delta"]
        if isinstance(delta, bool) or not isinstance(delta, (int, float)):
            fail("credit_delta", "$[%d].delta" % index, "must be numeric")
        reversal_of = event["reversal_of"]
        valid = event["verified"] is True and event["in_scope"] is True and bool(evidence_ids)
        if reversal_of is not None:
            original = next((row for row in accepted.values() if row["event_id"] == reversal_of), None)
            valid = valid and original is not None and original["kind"] == kind and float(delta) == -float(original["delta"])
        elif float(delta) < 0:
            valid = False
        if not valid:
            ignored.append({"event_id": event_id, "reason": "unverified_out_of_scope_or_invalid_reversal"}); continue
        normalized = {"event_id": event_id, "kind": kind, "delta": float(delta), "evidence_ids": evidence_ids, "reversal_of": reversal_of}
        accepted[key] = normalized; totals[kind] += float(delta)
    return {"totals": {key: round(value, 4) for key, value in totals.items()}, "accepted": list(accepted.values()), "ignored": ignored}


def derive_aggregate_evidence(events: Sequence[Mapping[str, Any]], *, minimum_cohort: int = 5) -> Dict[str, Any]:
    validated = [validate_learner_event(event) for event in events]
    learners = {event["learner_id"] for event in validated}
    if len(learners) < minimum_cohort:
        fail("cohort_safety", "$", "aggregate cohort is too small")
    for event in validated:
        consent = event["consent"]["aggregate_research"]
        if consent["allowed"] is not True or consent.get("revoked_at"):
            fail("aggregate_consent", event["event_id"], "separate active aggregate consent is required")
    dimensions: Dict[str, List[float]] = {}
    for event in validated:
        for name, row in event["mastery"].items():
            dimensions.setdefault(name, []).append(row["value"])
    means = {name: round(sum(values) / len(values), 4) for name, values in sorted(dimensions.items())}
    source_digest = hashlib.sha256(json.dumps(sorted(event["event_id"] for event in validated), separators=(",", ":")).encode()).hexdigest()
    result = {"schema_version": "hapa.language.aggregate-evidence.v1", "cohort_size": len(learners), "card_id": validated[0]["card_id"], "lesson_version": validated[0]["lesson_version"], "dimension_means": means, "source_event_set_digest": source_digest, "excluded_private_fields": ["learner_id", "private_evidence", "form_errors", "concept_errors", "raw_attempt", "raw_transcript", "raw_audio", "raw_video"], "consent": {"allowed": True, "cohort_safe": True}, "claim_class": "teaching_effectiveness_candidate"}
    if scan_public_payload(result):
        fail("aggregate_leak", "$", "aggregate result contains a prohibited field")
    return result


def propose_lesson_revision(proposal_id: str, baseline_version: str, candidate_version: str, aggregate: Mapping[str, Any], author_id: str) -> Dict[str, Any]:
    if aggregate.get("claim_class") != "teaching_effectiveness_candidate" or aggregate.get("consent", {}).get("cohort_safe") is not True:
        fail("aggregate_evidence", "$.aggregate", "a cohort-safe teaching-effectiveness candidate is required")
    return {"proposal_id": require_string(proposal_id, "$.proposal_id"), "baseline_version": require_string(baseline_version, "$.baseline_version"), "candidate_version": require_string(candidate_version, "$.candidate_version"), "aggregate": copy.deepcopy(dict(aggregate)), "author_id": require_string(author_id, "$.author_id"), "status": "proposed", "review": None}


def review_lesson_revision(proposal: Mapping[str, Any], reviewer_id: str, decision: str, note: str) -> Dict[str, Any]:
    result = copy.deepcopy(dict(proposal))
    if result.get("status") != "proposed": fail("lesson_review", "$.status", "only a proposed revision can be reviewed")
    if reviewer_id == result.get("author_id"): fail("lesson_self_approval", "$.reviewer_id", "lesson author cannot approve aggregate-derived revision")
    if decision not in {"accept", "revise", "reject"}: fail("lesson_review", "$.decision", "unsupported review decision")
    result["status"] = {"accept": "reviewed_accepted", "revise": "revision_requested", "reject": "rejected"}[decision]
    result["review"] = {"reviewer_id": require_string(reviewer_id, "$.reviewer_id"), "decision": decision, "note": require_string(note, "$.note")}
    return result


def select_lesson_version(baseline_version: str, reviewed_proposals: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    accepted = sorted((item for item in reviewed_proposals if item.get("status") == "reviewed_accepted"), key=lambda item: (item.get("candidate_version", ""), item.get("proposal_id", "")))
    if not accepted: return {"version": baseline_version, "reason": "baseline_no_reviewed_aggregate_revision", "proposal_id": None}
    chosen = accepted[-1]
    return {"version": chosen["candidate_version"], "reason": "reviewed_consent_safe_aggregate_revision", "proposal_id": chosen["proposal_id"], "baseline_available": baseline_version}
