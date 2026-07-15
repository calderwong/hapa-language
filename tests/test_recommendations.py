import copy
import json
import unittest
import uuid
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from hapa_language.domain.recommendations import (
    EXCLUDED_INPUTS,
    FACTOR_NAMES,
    RecommendationError,
    policy,
    recommend,
    validate_recommendation_profile,
    validate_recommendation_catalog,
    validate_request,
)
from hapa_language.domain.lessons import LESSON_STAGE_IDS


ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-07-15T12:00:00Z"
LEARNER = "learner:recommendation-test"


def load(code):
    return json.loads(
        (ROOT / "data" / "recommendations" / (code.lower() + ".json")).read_text(
            encoding="utf-8"
        )
    )


def card(code):
    return json.loads(
        (ROOT / "data" / "cards" / (code.lower() + ".json")).read_text(
            encoding="utf-8"
        )
    )


def request(**updates):
    value = {
        "schema_version": "hapa.language.recommendation-request.v1",
        "learner_id": LEARNER,
        "as_of": AS_OF,
        "limit": 2,
        "weights": {},
        "dry_run": True,
    }
    value.update(updates)
    return value


def learner(**updates):
    value = {
        "learner_id": LEARNER,
        "onboarding_complete": True,
        "known_languages": ["English", "Korean"],
        "goals": ["notice_meaning_differences", "conversation"],
    }
    value.update(updates)
    return value


def mastery(*, source="learner_action", uncertainty=0.2):
    return {
        name: {
            "value": 0.7,
            "evidence_strength": 0.8,
            "evidence_source": source,
            "uncertainty": uncertainty,
            "source_stage": "delayed_recall",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in (
            "recognition",
            "production",
            "conceptual_interpretation",
            "confidence",
        )
    }


def practice(code, index, *, at, stage="error_or_hesitation", concept=None, form=None, codes=None, source="learner_action"):
    profile = load(code)
    return {
        "schema_version": "hapa.language.practice-evidence.v2",
        "event_id": "practice:%s:%02d" % (code.lower(), index),
        "learner_id": LEARNER,
        "card_id": profile["card_id"],
        "lesson_id": "lesson:%s" % code.lower(),
        "lesson_version": "1.0.0",
        "stage": stage,
        "observed_at": at,
        "attempt": {},
        "feedback": {
            "codes": list(codes or []),
            "form_errors": list(form or []),
            "concept_errors": list(concept or []),
        },
        "mastery": mastery(source=source),
        "private_evidence": {"raw_transcript": "PRIVATE_CANARY"},
        "consent": {},
        "retention_status": {
            "policy": "local_until_deleted",
            "delete_after": None,
            "withdrawal_state": "active",
        },
        "privacy_class": "private_learner",
        "export_class": "never",
        "extensions": {},
    }


def trace_step(
    lesson_id,
    index,
    at,
    *,
    outcome="skipped",
    dimensions=None,
    form=None,
    concept=None,
    response_language=None,
    contribution_intent=None,
):
    stage_id = LESSON_STAGE_IDS[index]
    return {
        "trace_id": "urn:hapa:language:lesson-trace:"
        + str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                "%s:%d:%s" % (lesson_id, index, stage_id),
            )
        ),
        "stage_id": stage_id,
        "stage_index": index,
        "observed_at": at,
        "outcome": outcome,
        "dimensions": copy.deepcopy(dimensions or {}),
        "form_errors": list(form or []),
        "concept_errors": list(concept or []),
        "response_language": response_language,
        "contribution_intent": contribution_intent,
        "privacy_class": "private_learner",
        "export_class": "never",
    }


def lesson(code, *, status="completed", due="2026-07-15T11:00:00Z", quality="completed_with_evidence"):
    lesson_id = "lesson:%s" % code.lower()
    dimensions = {
        name: {
            "status": "observed",
            "observations": 1,
            "latest_value": 0.7,
            "latest_evidence_strength": 0.7,
            "latest_source": "learner_action",
            "latest_stage_id": "production",
        }
        for name in (
            "recognition",
            "production",
            "interpretation",
            "confidence",
        )
    }
    trace = []
    if status == "completed":
        for index in range(len(LESSON_STAGE_IDS)):
            observed = index in {0, 5}
            evidence = {}
            if index == 0:
                evidence = {
                    name: {
                        "value": 0.7,
                        "evidence_strength": 0.7,
                        "source": "learner_action",
                    }
                    for name in ("recognition", "interpretation", "confidence")
                }
            elif index == 5:
                evidence = {
                    "production": {
                        "value": 0.7,
                        "evidence_strength": 0.7,
                        "source": "learner_action",
                    }
                }
            trace.append(
                trace_step(
                    lesson_id,
                    index,
                    "2026-07-10T12:%02d:00Z" % (index + 1),
                    outcome="observed" if observed else "skipped",
                    dimensions=evidence,
                )
            )
    return {
        "lesson_id": lesson_id,
        "learner_id": LEARNER,
        "candidate_code": code,
        "status": status,
        "started_at": "2026-07-10T12:00:00Z",
        "completed_at": "2026-07-10T12:10:00Z" if status == "completed" else None,
        "review_due_at": due if status == "completed" else None,
        "completion_quality": quality if status == "completed" else None,
        "dimensions": dimensions,
        "sequence": list(LESSON_STAGE_IDS),
        "step_index": len(trace),
        "current_stage_id": (
            LESSON_STAGE_IDS[len(trace)]
            if len(trace) < len(LESSON_STAGE_IDS)
            else None
        ),
        "last_step_at": trace[-1]["observed_at"] if trace else None,
        "stage_trace": trace,
    }


def transfer_hypothesis(code, patterns, *, confidence=0.6, recorded_at="2026-07-14T12:00:00Z"):
    profile = load(code)
    return {
        "schema_version": "hapa.language.transfer-hypothesis.v1",
        "hypothesis_id": "hypothesis:%s:1" % code.lower(),
        "learner_id": LEARNER,
        "card_id": profile["card_id"],
        "lesson_id": "lesson:%s" % code.lower(),
        "target_language": "Japanese" if code in {"C01", "C03", "C07", "C09"} else "Italian",
        "concept_domain": "recommendation_test_domain",
        "statement_code": "recommendation_test_statement",
        "known_language_patterns": patterns,
        "status": "candidate",
        "learner_position": "unreviewed",
        "confidence": confidence,
        "evidence_ids": ["practice:%s:evidence" % code.lower()],
        "counterevidence_ids": [],
        "revision_of": None,
        "recorded_at": recorded_at,
        "truth_status": "revisable_hypothesis_not_personal_fact",
        "privacy_class": "private_learner",
        "export_class": "never",
        "extensions": {},
    }


class RecommendationCoreTests(unittest.TestCase):
    def setUp(self):
        self.profiles = {code: load(code) for code in ("C01", "C02")}
        self.cards = {code: card(code) for code in ("C01", "C02")}

    def project(self, **updates):
        values = {
            "request": request(),
            "profiles": self.profiles,
            "cards": self.cards,
            "learner_profile": learner(),
            "practices": [],
            "lessons": [],
            "hypotheses": [],
            "snapshot_digest": "a" * 64,
        }
        values.update(updates)
        return recommend(**values)

    def test_profiles_and_policy_expose_exact_twelve_factor_contract(self):
        all_profiles = {code: load(code) for code in ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09", "C10")}
        for profile in all_profiles.values():
            self.assertEqual(validate_recommendation_profile(profile), validate_recommendation_profile(copy.deepcopy(profile)))
        projected = self.project()
        self.assertEqual(policy()["factor_count"], 12)
        self.assertEqual(tuple(policy()["factors"]), FACTOR_NAMES)
        for recommendation in projected["recommendations"]:
            self.assertEqual(tuple(row["name"] for row in recommendation["factors"]), FACTOR_NAMES)
            self.assertEqual(len(recommendation["factors"]), 12)
        self.assertIn("llm_or_model_output", EXCLUDED_INPUTS)

    def test_request_is_exact_fixed_utc_and_integer_weighted(self):
        normalized = validate_request(request(weights={"personal_relevance": 1.25}))
        self.assertEqual(normalized["weights_bp"]["personal_relevance"], 12500)
        for bad in (
            request(as_of="2026-07-15T12:00:00+00:00"),
            request(weights={"personal_relevance": 1.00001}),
            request(weights={name: 0 for name in FACTOR_NAMES}),
            request(dry_run=False),
        ):
            with self.assertRaises(RecommendationError):
                validate_request(bad)

    def test_overdue_review_outranks_maximum_growth_and_satisfaction_is_explicit(self):
        boosted = request(weights={name: (2 if name != "interaction_cost" else 0) for name in FACTOR_NAMES})
        result = self.project(request=boosted, lessons=[lesson("C02")])
        self.assertEqual(result["recommendations"][0]["candidate_code"], "C02")
        self.assertEqual(result["recommendations"][0]["obligations"]["review"], 3)
        satisfied = practice(
            "C02",
            9,
            at="2026-07-15T11:30:00Z",
            stage="delayed_recall",
        )
        result = self.project(lessons=[lesson("C02")], practices=[satisfied])
        c02 = next(row for row in result["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(c02["obligations"]["review"], 0)
        self.assertEqual(c02["obligations"]["unsatisfied_reviews"], [])

    def test_invalid_review_due_fails_closed(self):
        with self.assertRaises(RecommendationError) as caught:
            self.project(lessons=[lesson("C01", due="soon")])
        self.assertEqual(caught.exception.code, "invalid_review_schedule")

    def test_one_open_concept_is_m2_and_same_code_twice_is_m3(self):
        one = practice(
            "C02", 1, at="2026-07-14T12:00:00Z", concept=["concept.container_support"]
        )
        result = self.project(practices=[one])
        c02 = next(row for row in result["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(c02["obligations"]["misconception"], 2)
        two = practice(
            "C02", 2, at="2026-07-14T13:00:00Z", concept=["concept.container_support"]
        )
        result = self.project(practices=[one, two])
        c02 = next(row for row in result["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(c02["obligations"]["misconception"], 3)

    def test_error_requires_later_coded_verified_resolution(self):
        error = practice(
            "C02", 1, at="2026-07-14T12:00:00Z", concept=["concept.container_support"]
        )
        wrong = practice(
            "C02",
            2,
            at="2026-07-14T13:00:00Z",
            stage="delayed_recall",
            codes=["resolved.different_code"],
            source="delayed_recall",
        )
        resolved = practice(
            "C02",
            3,
            at="2026-07-14T14:00:00Z",
            stage="delayed_recall",
            codes=["resolved.container_support"],
            source="delayed_recall",
        )
        first = self.project(practices=[error, wrong])
        row = next(row for row in first["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(row["obligations"]["misconception"], 2)
        second = self.project(practices=[error, resolved])
        row = next(row for row in second["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(row["obligations"]["misconception"], 0)

    def test_unknowns_are_neutral_full_uncertainty_and_cost_is_inverted(self):
        row = self.project()["recommendations"][0]
        factors = {factor["name"]: factor for factor in row["factors"]}
        for name in ("retention_gain", "bridge_strength"):
            self.assertEqual(factors[name]["value"], 0.5)
            self.assertEqual(factors[name]["uncertainty"], 1.0)
            self.assertEqual(factors[name]["interval"], [0.0, 1.0])
        self.assertAlmostEqual(
            factors["interaction_cost"]["effective_value"],
            1.0 - factors["interaction_cost"]["value"],
            places=4,
        )

    def test_never_started_cards_have_zero_evidence_lane_and_zero_gap_tiebreak(self):
        result = self.project()
        self.assertTrue(
            all(
                row["obligations"]["evidence_gap"] == 0
                and row["obligations"]["required_dimension_gaps"] == []
                for row in result["recommendations"]
            )
        )

    def test_input_permutation_and_lesson_selection_are_rank_invariant(self):
        first = self.project()
        profiles = {"C02": self.profiles["C02"], "C01": self.profiles["C01"]}
        cards = {"C02": self.cards["C02"], "C01": self.cards["C01"]}
        second = self.project(
            profiles=profiles,
            cards=cards,
            lesson_selections={
                "C01": {
                    "version": "reviewed-v99",
                    "baseline_available": "1.0.0",
                    "proposal_id": "proposal:c01:reviewed",
                    "adaptation_label": "adapted_from_aggregate_evidence",
                    "later_learners_only": True,
                    "proven_better": False,
                    "linguistic_truth": False,
                    "cultural_truth": False,
                }
            },
        )
        self.assertEqual(
            [row["candidate_code"] for row in first["recommendations"]],
            [row["candidate_code"] for row in second["recommendations"]],
        )
        by_code = {row["candidate_code"]: row for row in second["recommendations"]}
        selection = by_code["C01"]["lesson_selection"]
        self.assertEqual(selection["rank_effect"], "none")
        self.assertEqual(selection["proposal_id"], "proposal:c01:reviewed")
        self.assertTrue(selection["later_learners_only"])
        self.assertFalse(selection["proven_better"])
        self.assertFalse(selection["linguistic_truth"])
        self.assertFalse(selection["cultural_truth"])
        first_by_code = {row["candidate_code"]: row for row in first["recommendations"]}
        first_c01 = copy.deepcopy(first_by_code["C01"])
        second_c01 = copy.deepcopy(by_code["C01"])
        first_c01.pop("lesson_selection")
        second_c01.pop("lesson_selection")
        self.assertEqual(first_c01, second_c01)

    def test_private_canary_and_prohibited_injected_signals_never_project_or_rank(self):
        evidence = practice("C01", 1, at="2026-07-14T12:00:00Z")
        before = self.project(practices=[evidence])
        evidence.update(
            {
                "clicks": 999999,
                "dwell_time": 999999,
                "source_count": 999999,
                "speaker_population": 999999,
                "aggregate_mean": 1,
                "llm_score": 1,
            }
        )
        after = self.project(practices=[evidence])
        self.assertEqual(
            [row["candidate_code"] for row in before["recommendations"]],
            [row["candidate_code"] for row in after["recommendations"]],
        )
        self.assertNotIn("PRIVATE_CANARY", json.dumps(after))

    def test_all_known_language_matches_are_unranked_and_missing_copy_is_visible(self):
        hypothesis = transfer_hypothesis(
            "C01",
            [
                {"language": "English", "pattern_code": "distance_demonstrative_frame", "relation": "possible_interference"},
                {"language": "Korean", "pattern_code": "deictic_attention_frame", "relation": "possible_bridge"},
                {"language": "English", "pattern_code": "missing_copy", "relation": "alternative_explanation"},
            ],
        )
        hypothesis["learner_position"] = "confirmed"
        hypothesis["counterevidence_ids"] = ["practice:c01:counterevidence"]
        row = next(
            row
            for row in self.project(hypotheses=[hypothesis])["recommendations"]
            if row["candidate_code"] == "C01"
        )
        self.assertEqual(len(row["known_language_bridges"]), 3)
        self.assertTrue(
            all(item["hypothesis_id"] == "hypothesis:c01:1" for item in row["known_language_bridges"])
        )
        self.assertTrue(
            all(item["evidence_count"] == 1 and item["counterevidence_count"] == 1 for item in row["known_language_bridges"])
        )
        missing = next(
            item
            for item in row["known_language_bridges"]
            if item["pattern_code"] == "missing_copy"
        )
        self.assertIsNone(missing["text"])
        self.assertEqual(missing["explanation_code"], "coded_explanation_unavailable")
        self.assertTrue(all("pivot" not in json.dumps(item).lower() for item in row["known_language_bridges"]))

    def test_undeclared_known_language_cannot_affect_risk_or_bridge_factor(self):
        hypothesis = transfer_hypothesis(
            "C01",
            [
                {"language": "Korean", "pattern_code": "deictic_attention_frame", "relation": "possible_interference"}
            ],
            confidence=0.9,
        )
        declared = self.project(hypotheses=[hypothesis])
        removed = self.project(
            hypotheses=[hypothesis],
            learner_profile=learner(known_languages=["English"]),
        )
        declared_c01 = next(row for row in declared["recommendations"] if row["candidate_code"] == "C01")
        removed_c01 = next(row for row in removed["recommendations"] if row["candidate_code"] == "C01")
        declared_factors = {row["name"]: row for row in declared_c01["factors"]}
        removed_factors = {row["name"]: row for row in removed_c01["factors"]}
        self.assertEqual(declared_factors["transfer_risk"]["value"], 0.9)
        self.assertEqual(removed_factors["transfer_risk"]["value"], 0.7)
        self.assertEqual(removed_factors["bridge_strength"]["uncertainty"], 1.0)
        self.assertEqual(removed_c01["known_language_bridges"], [])

    def test_only_current_hypothesis_heads_affect_risk_and_bridge_projection(self):
        root = transfer_hypothesis(
            "C01",
            [
                {
                    "language": "English",
                    "pattern_code": "distance_demonstrative_frame",
                    "relation": "possible_interference",
                }
            ],
            confidence=0.95,
            recorded_at="2026-07-14T10:00:00Z",
        )
        child = copy.deepcopy(root)
        child.update(
            {
                "hypothesis_id": "hypothesis:c01:2",
                "known_language_patterns": [
                    {
                        "language": "Korean",
                        "pattern_code": "deictic_attention_frame",
                        "relation": "possible_bridge",
                    }
                ],
                "status": "revised",
                "learner_position": "confirmed",
                "confidence": 0.25,
                "revision_of": root["hypothesis_id"],
                "recorded_at": "2026-07-14T11:00:00Z",
            }
        )
        projected = self.project(hypotheses=[root, child])
        c01 = next(
            row
            for row in projected["recommendations"]
            if row["candidate_code"] == "C01"
        )
        factors = {factor["name"]: factor for factor in c01["factors"]}
        self.assertEqual(factors["transfer_risk"]["value"], 0.7)
        self.assertEqual(factors["bridge_strength"]["value"], 0.25)
        self.assertEqual(
            {row["hypothesis_id"] for row in c01["known_language_bridges"]},
            {"hypothesis:c01:2"},
        )

        with self.assertRaises(RecommendationError) as caught:
            self.project(hypotheses=[child])
        self.assertEqual(caught.exception.code, "invalid_trajectory_history")

        cross_scope_child = copy.deepcopy(child)
        cross_scope_child["learner_id"] = "learner:other-lineage-scope"
        with self.assertRaises(RecommendationError) as caught:
            self.project(hypotheses=[root, cross_scope_child])
        self.assertEqual(caught.exception.code, "invalid_trajectory_history")

        rejected = copy.deepcopy(child)
        rejected.update(
            {
                "hypothesis_id": "hypothesis:c01:3",
                "status": "rejected",
                "learner_position": "rejected",
                "revision_of": child["hypothesis_id"],
                "recorded_at": "2026-07-14T11:30:00Z",
            }
        )
        terminated = self.project(hypotheses=[root, child, rejected])
        terminated_c01 = next(
            row
            for row in terminated["recommendations"]
            if row["candidate_code"] == "C01"
        )
        self.assertEqual(terminated_c01["known_language_bridges"], [])

    def test_c08_gesture_and_c09_pronunciation_debt_are_profile_scoped(self):
        for code, expected_gap in (("C08", "gesture_observation"), ("C09", "pronunciation")):
            profile = load(code)
            evidence = practice(code, 1, at="2026-07-14T12:00:00Z", stage="novel_application")
            result = recommend(
                request=request(limit=1),
                profiles={code: profile},
                cards={code: card(code)},
                learner_profile=learner(),
                practices=[evidence],
                lessons=[],
                hypotheses=[],
                snapshot_digest="b" * 64,
            )
            row = result["recommendations"][0]
            self.assertEqual(row["obligations"]["evidence_gap"], 2)
            self.assertIn(expected_gap, row["obligations"]["required_dimension_gaps"])

    def test_c01_golden_story_codes_have_explicit_resolution_rules(self):
        story = json.loads(
            (ROOT / "tests" / "fixtures" / "golden" / "c01_story.json").read_text(
                encoding="utf-8"
            )
        )
        command = story["commands"]["practice_record"]["command"]
        emitted = {
            ("concept", code) for code in command["feedback"]["concept_errors"]
        } | {("form", code) for code in command["feedback"]["form_errors"]}
        registered = {
            (row["error_domain"], row["error_code"])
            for row in self.profiles["C01"]["misconception_rules"]
        }
        self.assertTrue(emitted.issubset(registered))

    def test_invalid_current_trajectory_confidence_fails_closed(self):
        hypothesis = transfer_hypothesis(
            "C01",
            [
                {"language": "English", "pattern_code": "distance_demonstrative_frame", "relation": "possible_interference"}
            ],
            confidence=1.01,
        )
        with self.assertRaises(RecommendationError) as caught:
            self.project(hypotheses=[hypothesis])
        self.assertEqual(caught.exception.code, "invalid_trajectory_confidence")

    def test_real_safe_shape_withdrawal_excludes_practice_from_every_lane_and_factor(self):
        active = practice(
            "C02",
            1,
            at="2026-07-14T12:00:00Z",
            concept=["concept.container_support"],
        )
        included = self.project(practices=[active])
        withdrawn = copy.deepcopy(active)
        withdrawn["retention_status"]["withdrawal_state"] = "withdrawn"
        excluded = self.project(practices=[withdrawn])
        included_c02 = next(row for row in included["recommendations"] if row["candidate_code"] == "C02")
        excluded_c02 = next(row for row in excluded["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(included_c02["obligations"]["misconception"], 2)
        self.assertEqual(excluded_c02["obligations"]["misconception"], 0)
        for state in ("deleted", "deletion_requested"):
            removed = copy.deepcopy(active)
            removed["retention_status"]["withdrawal_state"] = state
            row = next(
                row
                for row in self.project(practices=[removed])["recommendations"]
                if row["candidate_code"] == "C02"
            )
            self.assertEqual(row["obligations"]["misconception"], 0)

    def test_as_of_excludes_future_practice_trace_lesson_start_and_hypothesis(self):
        baseline = self.project()
        future_practice = practice(
            "C01",
            1,
            at="2026-07-16T12:00:00Z",
            concept=["concept.distance_only_rule"],
        )
        future_hypothesis = transfer_hypothesis(
            "C01",
            [
                {"language": "English", "pattern_code": "distance_demonstrative_frame", "relation": "possible_interference"}
            ],
            confidence=0.99,
            recorded_at="2026-07-16T12:00:00Z",
        )
        future_start = lesson("C01", status="active", due=None)
        future_start["started_at"] = "2026-07-16T12:00:00Z"
        future_start["completed_at"] = None
        future_trace = lesson("C02", status="active", due=None)
        future_trace["stage_trace"] = [
            trace_step(
                future_trace["lesson_id"],
                0,
                "2026-07-16T12:00:00Z",
                outcome="needs_retry",
                concept=["concept.container_support"],
            )
        ]
        future_trace["step_index"] = 1
        future_trace["current_stage_id"] = LESSON_STAGE_IDS[1]
        future_trace["last_step_at"] = "2026-07-16T12:00:00Z"
        projected = self.project(
            practices=[future_practice],
            lessons=[future_start],
            hypotheses=[future_hypothesis],
        )
        self.assertEqual(projected, baseline)
        trace_projection = self.project(lessons=[future_trace])
        trace_c02 = next(row for row in trace_projection["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(trace_c02["obligations"]["misconception"], 0)

    def test_future_completion_is_treated_as_current_active_path_not_due_review(self):
        future = lesson("C02", due="2026-07-18T12:00:00Z")
        future["completed_at"] = "2026-07-16T12:00:00Z"
        active = copy.deepcopy(future)
        active["status"] = "active"
        active["completed_at"] = None
        active["review_due_at"] = None
        active["completion_quality"] = None
        future_row = next(row for row in self.project(lessons=[future])["recommendations"] if row["candidate_code"] == "C02")
        active_row = next(row for row in self.project(lessons=[active])["recommendations"] if row["candidate_code"] == "C02")
        self.assertEqual(future_row, active_row)
        self.assertEqual(future_row["obligations"]["review"], 0)

    def test_snapshot_selection_and_hypothesis_inputs_are_strict(self):
        with self.assertRaises(RecommendationError) as caught:
            self.project(snapshot_digest="not-a-digest")
        self.assertEqual(caught.exception.code, "invalid_snapshot_digest")
        with self.assertRaises(RecommendationError) as caught:
            self.project(lesson_selections={"C01": {"version": "loose"}})
        self.assertEqual(caught.exception.code, "invalid_lesson_selection")
        malformed = transfer_hypothesis(
            "C01",
            [{"language": "English", "pattern_code": "distance_demonstrative_frame", "relation": "possible_bridge"}],
        )
        malformed["unexpected"] = "opaque"
        with self.assertRaises(RecommendationError) as caught:
            self.project(hypotheses=[malformed])
        self.assertEqual(caught.exception.code, "invalid_trajectory_history")

    def test_basis_point_rounding_is_half_up_and_utility_display_is_decimal_stable(self):
        evidence = practice("C02", 1, at="2026-07-14T12:00:00Z", stage="delayed_recall")
        evidence["mastery"]["retention"] = {
            "value": 0.33335,
            "evidence_strength": 0.5,
            "evidence_source": "delayed_recall",
            "uncertainty": 0.12345,
            "source_stage": "delayed_recall",
            "observed": True,
            "mastery_claimed": False,
        }
        row = next(row for row in self.project(practices=[evidence])["recommendations"] if row["candidate_code"] == "C02")
        factors = {factor["name"]: factor for factor in row["factors"]}
        self.assertEqual(factors["retention_gain"]["value"], 0.6666)
        self.assertEqual(factors["retention_gain"]["uncertainty"], 0.1235)
        expected = float(
            (Decimal(row["growth"]["numerator"]) / Decimal(row["growth"]["denominator"])).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
        )
        self.assertEqual(row["growth"]["utility"], expected)

    def test_nested_mastery_signals_and_invalid_evidence_fail_closed(self):
        probes = []
        extra = practice("C01", 1, at="2026-07-14T12:00:00Z")
        extra["mastery"]["recognition"]["llm_score"] = 1
        probes.append(extra)
        source = practice("C01", 2, at="2026-07-14T12:00:00Z")
        source["mastery"]["recognition"]["evidence_source"] = "popularity_model"
        probes.append(source)
        observed = practice("C01", 3, at="2026-07-14T12:00:00Z")
        observed["mastery"]["recognition"]["observed"] = "yes"
        probes.append(observed)
        value = practice("C01", 4, at="2026-07-14T12:00:00Z")
        value["mastery"]["recognition"]["value"] = 1.1
        probes.append(value)
        for probe in probes:
            with self.assertRaises(RecommendationError) as caught:
                self.project(practices=[probe])
            self.assertEqual(caught.exception.code, "invalid_practice_history")

    def test_every_factor_projects_review_status_and_evidence_debt(self):
        row = self.project()["recommendations"][0]
        self.assertEqual(len(row["factors"]), 12)
        self.assertTrue(
            all(
                factor["review_status"]
                and factor["evidence_debt"]
                for factor in row["factors"]
            )
        )
        personal = next(factor for factor in row["factors"] if factor["name"] == "personal_relevance")
        interaction = next(factor for factor in row["factors"] if factor["name"] == "interaction_cost")
        self.assertIn("authored_goal_fit", personal["basis"])
        self.assertIn("mean_of_bounded", interaction["basis"])

    def test_malformed_lesson_error_arrays_fail_stable(self):
        malformed = lesson("C02", status="active", due=None)
        malformed["stage_trace"] = [
            trace_step(
                malformed["lesson_id"],
                0,
                "2026-07-14T12:00:00Z",
                outcome="needs_retry",
            )
        ]
        malformed["stage_trace"][0]["form_errors"] = "not-an-array"
        malformed["step_index"] = 1
        malformed["current_stage_id"] = LESSON_STAGE_IDS[1]
        malformed["last_step_at"] = "2026-07-14T12:00:00Z"
        with self.assertRaises(RecommendationError) as caught:
            self.project(lessons=[malformed])
        self.assertEqual(caught.exception.code, "invalid_lesson_history")


class RecommendationCatalogTests(unittest.TestCase):
    def setUp(self):
        self.index = json.loads((ROOT / "data" / "recommendations" / "index.json").read_text(encoding="utf-8"))
        self.documents = {
            entry["path"]: json.loads((ROOT / "data" / entry["path"]).read_text(encoding="utf-8"))
            for entry in self.index["profiles"]
        }
        self.cards = {code: card(code) for code in ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09", "C10")}
        self.claims = {
            code: json.loads((ROOT / "data" / "claims" / (code.lower() + ".json")).read_text(encoding="utf-8"))
            for code in self.cards
        }
        registry = json.loads((ROOT / "data" / "source-registry.json").read_text(encoding="utf-8"))
        self.sources = {row["identity"]["global_id"]: row for row in registry["sources"]}

    def validate(self, **updates):
        values = {
            "index": self.index,
            "profile_documents": self.documents,
            "cards": self.cards,
            "claims": self.claims,
            "sources": self.sources,
        }
        values.update(updates)
        return validate_recommendation_catalog(**values)

    def test_complete_catalog_closure_is_permutation_invariant(self):
        first = self.validate()
        reversed_index = copy.deepcopy(self.index)
        reversed_index["profiles"].reverse()
        second = self.validate(
            index=reversed_index,
            profile_documents=dict(reversed(list(self.documents.items()))),
            cards=dict(reversed(list(self.cards.items()))),
            claims=dict(reversed(list(self.claims.items()))),
        )
        self.assertEqual(set(first["profiles"]), set(self.cards))
        self.assertEqual(len(first["profiles"]), 10)
        self.assertEqual(first["catalog_digest"], second["catalog_digest"])

    def test_catalog_closure_rejects_drift_and_unsafe_index(self):
        probes = []
        documents = copy.deepcopy(self.documents)
        documents["recommendations/c01.json"]["card_version"] = "9.9.9"
        probes.append({"profile_documents": documents})
        missing_source = dict(self.sources)
        missing_source.pop(next(iter(self.claims["C01"]["claims"][0]["evidence"])))
        probes.append({"sources": missing_source})
        duplicate = copy.deepcopy(self.index)
        duplicate["profiles"].append(copy.deepcopy(duplicate["profiles"][0]))
        probes.append({"index": duplicate})
        traversal = copy.deepcopy(self.index)
        traversal["profiles"][0]["path"] = "../c01.json"
        probes.append({"index": traversal})
        missing_rule = copy.deepcopy(self.documents)
        missing_rule["recommendations/c01.json"]["misconception_rules"] = [
            row
            for row in missing_rule["recommendations/c01.json"]["misconception_rules"]
            if row["error_code"] != "concept.distance_only_rule"
        ]
        probes.append({"profile_documents": missing_rule})
        cross_card = copy.deepcopy(self.documents)
        cross_card["recommendations/c01.json"]["static_factors"]["evidence_confidence"]["evidence_refs"] = [
            self.documents["recommendations/c02.json"]["static_factors"]["evidence_confidence"]["evidence_refs"][0]
        ]
        probes.append({"profile_documents": cross_card})
        for probe in probes:
            with self.assertRaises(RecommendationError) as caught:
                self.validate(**probe)
            self.assertEqual(caught.exception.code, "recommendation_content_closure_invalid")

    def test_projection_schema_is_exact_and_matches_runtime_nested_shapes(self):
        schema = json.loads(
            (ROOT / "schemas" / "recommendation-projection.schema.json").read_text(
                encoding="utf-8"
            )
        )
        profile_schema = json.loads(
            (ROOT / "schemas" / "recommendation-profile.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(schema["additionalProperties"])
        for name in (
            "policy",
            "weights",
            "factor",
            "review",
            "openError",
            "obligations",
            "growth",
            "bridge",
            "lessonSelection",
            "recommendation",
        ):
            self.assertFalse(schema["$defs"][name]["additionalProperties"])
        self.assertEqual(tuple(schema["$defs"]["factorName"]["enum"]), FACTOR_NAMES)
        self.assertEqual(
            profile_schema["properties"]["bridge_explanations"]["items"]["properties"]["text"]["maxLength"],
            500,
        )
        catalog = self.validate()
        result = recommend(
            request=request(limit=1),
            profiles=catalog["profiles"],
            cards=self.cards,
            learner_profile=learner(),
            practices=[],
            lessons=[],
            hypotheses=[],
            snapshot_digest="c" * 64,
        )
        self.assertEqual(set(result), set(schema["required"]))
        row = result["recommendations"][0]
        self.assertEqual(set(row), set(schema["$defs"]["recommendation"]["required"]))
        self.assertEqual(set(row["factors"][0]), set(schema["$defs"]["factor"]["required"]))
        self.assertEqual(set(row["obligations"]), set(schema["$defs"]["obligations"]["required"]))
        self.assertEqual(set(row["growth"]), set(schema["$defs"]["growth"]["required"]))
        self.assertEqual(set(row["lesson_selection"]), set(schema["$defs"]["lessonSelection"]["required"]))


if __name__ == "__main__":
    unittest.main()
