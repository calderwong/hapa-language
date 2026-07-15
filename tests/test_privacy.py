import copy
import unittest

from hapa_language.contracts import ContractError
from hapa_language.domain import apply_credit_events, derive_aggregate_evidence, propose_lesson_revision, review_lesson_revision, select_lesson_version, validate_learner_event


def learner_event(number=1):
    mastery = {
        name: {
            "value": 0.5 + number / 100.0,
            "evidence_strength": 0.6,
            "evidence_source": "direct_observation",
            "uncertainty": 0.4,
            "source_stage": "novel_application",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in ("recognition", "production", "conceptual_interpretation", "confidence")
    }
    return {
        "schema_version": "hapa.language.practice-evidence.v2",
        "event_id": "private-event-%d" % number,
        "learner_id": "learner-%d" % number,
        "card_id": "card-c01",
        "lesson_id": None,
        "lesson_version": "1.0.0",
        "stage": "novel_application",
        "observed_at": "2026-07-14T12:00:00Z",
        "attempt": {
            "cue_id": "cue.%d" % number,
            "response_mode": "typed",
            "response_present": True,
            "intervention": {"kind": "none", "applied": False},
            "outcome": "successful",
        },
        "feedback": {
            "codes": ["feedback.observed"],
            "form_errors": ["form.word_order"],
            "concept_errors": ["concept.frame_selection"],
        },
        "mastery": mastery,
        "private_evidence": {"raw_transcript": "HAPA_PRIVATE_CANARY_%d" % number, "hesitation_pattern": [1, 2]},
        "consent": {
            "contribution": {"allowed": False, "scope": [], "recorded_at": None, "revoked_at": None},
            "aggregate_research": {"allowed": True, "scope": ["lesson-effectiveness"], "recorded_at": "2026-07-14T12:01:00Z", "revoked_at": None},
        },
        "retention": {"policy": "local_until_deleted", "delete_after": None, "withdrawal_state": "active"},
        "privacy_class": "private_learner",
        "export_class": "never",
        "extensions": {},
    }


class PrivacyContractTests(unittest.TestCase):
    def test_private_event_keeps_error_classes_separate(self):
        event = validate_learner_event(learner_event()); self.assertEqual(event["export_class"], "never"); self.assertNotEqual(event["feedback"]["form_errors"], event["feedback"]["concept_errors"])

    def test_raw_attempt_cannot_be_relabeled_public(self):
        event = learner_event(); event["export_class"] = "public_feed"
        with self.assertRaisesRegex(ContractError, "private_export"): validate_learner_event(event)

    def test_aggregate_is_minimized_consent_safe_and_bounded(self):
        events = [learner_event(number) for number in range(1, 6)]; aggregate = derive_aggregate_evidence(events); rendered = repr(aggregate)
        self.assertEqual(aggregate["cohort_size"], 5); self.assertNotIn("learner-", rendered); self.assertNotIn("HAPA_PRIVATE_CANARY", rendered)
        with self.assertRaisesRegex(ContractError, "cohort_safety"): derive_aggregate_evidence(events[:4])
        revoked = copy.deepcopy(events); revoked[0]["consent"]["aggregate_research"]["allowed"] = False; revoked[0]["consent"]["aggregate_research"]["revoked_at"] = "2026-07-14T13:00:00Z"
        with self.assertRaisesRegex(ContractError, "aggregate_consent"): derive_aggregate_evidence(revoked)

    def test_credit_ledgers_are_separate_idempotent_and_reversible(self):
        rows = [{"event_id": "learn", "idempotency_key": "a", "kind": "learning", "delta": 5, "evidence_ids": ["attempt-1"], "reversal_of": None, "verified": True, "in_scope": True}, {"event_id": "duplicate", "idempotency_key": "a", "kind": "learning", "delta": 5, "evidence_ids": ["attempt-1"], "reversal_of": None, "verified": True, "in_scope": True}, {"event_id": "teach", "idempotency_key": "b", "kind": "teaching", "delta": 3, "evidence_ids": ["review-1"], "reversal_of": None, "verified": True, "in_scope": True}, {"event_id": "discover", "idempotency_key": "c", "kind": "discovery", "delta": 2, "evidence_ids": ["claim-1"], "reversal_of": None, "verified": True, "in_scope": True}, {"event_id": "reverse", "idempotency_key": "d", "kind": "learning", "delta": -5, "evidence_ids": ["repair-1"], "reversal_of": "learn", "verified": True, "in_scope": True}]
        result = apply_credit_events(rows); self.assertEqual(result["totals"], {"learning": 0.0, "teaching": 3.0, "discovery": 2.0}); self.assertEqual(result["ignored"][0]["reason"], "duplicate_idempotency_key")

    def test_aggregate_revision_requires_review_then_serves_later(self):
        aggregate = derive_aggregate_evidence([learner_event(number) for number in range(1, 6)]); proposal = propose_lesson_revision("proposal-1", "1.0.0", "1.1.0", aggregate, "author")
        with self.assertRaisesRegex(ContractError, "lesson_self_approval"): review_lesson_revision(proposal, "author", "accept", "self")
        reviewed = review_lesson_revision(proposal, "teacher-reviewer", "accept", "Scoped teaching review"); selected = select_lesson_version("1.0.0", [reviewed]); self.assertEqual(selected["version"], "1.1.0"); self.assertEqual(selected["baseline_available"], "1.0.0")


if __name__ == "__main__": unittest.main()
