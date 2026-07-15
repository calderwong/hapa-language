"""Adversarial recommendation regressions from the 2026-07-15 audit.

These tests intentionally exercise stored-state and authored-content boundaries
that are stricter than ordinary happy-path fixtures.  A malformed projection
input must either be rejected with a stable ``RecommendationError`` or be
deterministically excluded at the caller-supplied ``as_of`` boundary; Python
container and date exceptions are never part of the public contract.
"""

from __future__ import annotations

import copy
import json
import unittest

from hapa_language.domain.recommendations import (
    RecommendationError,
    recommend,
    validate_recommendation_catalog,
    validate_recommendation_profile,
)
from hapa_language.domain.lessons import initial_dimension_state
from tests.test_recommendations import (
    AS_OF,
    ROOT,
    card,
    learner,
    lesson,
    load,
    practice,
    request,
    trace_step,
    transfer_hypothesis,
)


ALL_CODES = tuple("C%02d" % number for number in range(1, 11))


def safe_practice(code: str, index: int, **updates):
    """Return the minimized service projection used by recommendations."""

    row = practice(code, index, **updates)
    if "retention" in row:
        row["retention_status"] = row.pop("retention")
    row.pop("private_evidence", None)
    row.pop("consent", None)
    row["evidence_custody"] = "private_learner_non_exportable"
    return row


def stored_lesson(code: str, **updates):
    """Return the real lesson-engine dimension shape, not a compact test double."""

    row = lesson(code, **updates)
    row["dimensions"] = initial_dimension_state()
    return row


def active_lesson(code: str, lesson_id: str, *, at: str, dimensions=None):
    """Return a small, internally consistent active lesson state."""

    row = stored_lesson(code, status="active", due=None)
    row.update(
        {
            "lesson_id": lesson_id,
            "completed_at": None,
            "review_due_at": None,
            "completion_quality": None,
            "last_step_at": at,
            "stage_trace": [
                trace_step(
                    lesson_id,
                    0,
                    at,
                    outcome="observed",
                    dimensions=dimensions,
                )
            ],
            "step_index": 1,
            "current_stage_id": "transfer_detection",
        }
    )
    return row


def observed_dimension(value=0.7, strength=0.8, source="learner_action"):
    return {
        "value": value,
        "evidence_strength": strength,
        "source": source,
    }


class RecommendationAuditHarness(unittest.TestCase):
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
            "snapshot_digest": "d" * 64,
        }
        values.update(updates)
        return recommend(**values)

    def assert_error(self, code, **updates):
        with self.assertRaises(RecommendationError) as caught:
            self.project(**updates)
        self.assertEqual(caught.exception.code, code)

    def test_retention_status_is_exact_and_never_falls_back_when_present(self):
        base = safe_practice("C02", 1, at="2026-07-14T12:00:00Z")
        probes = []

        malformed_with_legacy_fallback = copy.deepcopy(base)
        malformed_with_legacy_fallback["retention_status"] = None
        malformed_with_legacy_fallback["retention"] = {
            "policy": "local_until_deleted",
            "delete_after": None,
            "withdrawal_state": "active",
        }
        probes.append(malformed_with_legacy_fallback)

        extra = copy.deepcopy(base)
        extra["retention_status"]["opaque"] = "ignored"
        probes.append(extra)

        missing = copy.deepcopy(base)
        missing["retention_status"].pop("delete_after")
        probes.append(missing)

        bad_policy = copy.deepcopy(base)
        bad_policy["retention_status"]["policy"] = "keep_forever"
        probes.append(bad_policy)

        inconsistent_policy = copy.deepcopy(base)
        inconsistent_policy["retention_status"]["delete_after"] = AS_OF
        probes.append(inconsistent_policy)

        conflicting = copy.deepcopy(base)
        conflicting["retention"] = copy.deepcopy(conflicting["retention_status"])
        conflicting["retention"]["withdrawal_state"] = "withdrawn"
        probes.append(conflicting)

        for index, probe in enumerate(probes):
            with self.subTest(index=index):
                self.assert_error("invalid_practice_history", practices=[probe])

    def test_retention_is_validated_before_withdrawn_evidence_is_excluded(self):
        row = safe_practice("C02", 1, at="2026-07-14T12:00:00Z")
        row["retention_status"].update(
            {"withdrawal_state": "withdrawn", "unexpected": "must-not-bypass-validation"}
        )
        self.assert_error("invalid_practice_history", practices=[row])

    def test_form_concept_conflict_fails_closed(self):
        row = safe_practice("C02", 1, at="2026-07-14T12:00:00Z")
        row["feedback"]["form_errors"] = ["error.same_code"]
        row["feedback"]["concept_errors"] = ["error.same_code"]
        self.assert_error("invalid_practice_history", practices=[row])

    def test_practice_code_arrays_are_unique_and_bounded_to_64(self):
        for field in ("codes", "form_errors", "concept_errors"):
            duplicate = safe_practice("C02", 1, at="2026-07-14T12:00:00Z")
            duplicate["feedback"][field] = ["audit.same", "audit.same"]
            with self.subTest(field=field, condition="duplicate"):
                self.assert_error("invalid_practice_history", practices=[duplicate])

            oversized = safe_practice("C02", 2, at="2026-07-14T12:00:00Z")
            oversized["feedback"][field] = [
                "audit.code_%02d" % index for index in range(65)
            ]
            with self.subTest(field=field, condition="max64"):
                self.assert_error("invalid_practice_history", practices=[oversized])

    def test_lesson_code_arrays_are_unique_and_bounded_to_64(self):
        for field in ("form_errors", "concept_errors"):
            duplicate = active_lesson(
                "C02", "lesson:audit-code-duplicate", at="2026-07-14T12:00:00Z"
            )
            duplicate["stage_trace"][0][field] = ["audit.same", "audit.same"]
            with self.subTest(field=field, condition="duplicate"):
                self.assert_error("invalid_lesson_history", lessons=[duplicate])

            oversized = active_lesson(
                "C02", "lesson:audit-code-oversized", at="2026-07-14T12:00:00Z"
            )
            oversized["stage_trace"][0][field] = [
                "audit.code_%02d" % index for index in range(65)
            ]
            with self.subTest(field=field, condition="max64"):
                self.assert_error("invalid_lesson_history", lessons=[oversized])

    def test_nested_lesson_evidence_cannot_spoof_an_observed_dimension(self):
        valid = active_lesson(
            "C02",
            "lesson:audit-valid-evidence",
            at="2026-07-14T12:00:00Z",
            dimensions={"recognition": observed_dimension()},
        )
        self.project(lessons=[valid])

        probes = []
        scalar_dimensions = copy.deepcopy(valid)
        scalar_dimensions["stage_trace"][0]["dimensions"] = "recognition"
        probes.append(scalar_dimensions)

        unknown_dimension = copy.deepcopy(valid)
        unknown_dimension["stage_trace"][0]["dimensions"] = {
            "popularity": observed_dimension()
        }
        probes.append(unknown_dimension)

        scalar_row = copy.deepcopy(valid)
        scalar_row["stage_trace"][0]["dimensions"] = {"recognition": True}
        probes.append(scalar_row)

        missing_fields = copy.deepcopy(valid)
        missing_fields["stage_trace"][0]["dimensions"] = {
            "recognition": {"value": 0.7}
        }
        probes.append(missing_fields)

        out_of_range = copy.deepcopy(valid)
        out_of_range["stage_trace"][0]["dimensions"] = {
            "recognition": observed_dimension(value=1.01)
        }
        probes.append(out_of_range)

        prohibited_source = copy.deepcopy(valid)
        prohibited_source["stage_trace"][0]["dimensions"] = {
            "recognition": observed_dimension(source="llm_score")
        }
        probes.append(prohibited_source)

        for index, probe in enumerate(probes):
            with self.subTest(index=index):
                self.assert_error("invalid_lesson_history", lessons=[probe])

    def test_duplicate_history_identities_fail_closed(self):
        event = safe_practice(
            "C02",
            1,
            at="2026-07-14T12:00:00Z",
            concept=["concept.container_support"],
        )
        self.assert_error(
            "invalid_practice_history", practices=[event, copy.deepcopy(event)]
        )

        completed = stored_lesson("C02")
        self.assert_error(
            "invalid_lesson_history", lessons=[completed, copy.deepcopy(completed)]
        )

        hypothesis = transfer_hypothesis(
            "C01",
            [
                {
                    "language": "English",
                    "pattern_code": "distance_demonstrative_frame",
                    "relation": "possible_bridge",
                }
            ],
        )
        self.assert_error(
            "invalid_trajectory_history",
            hypotheses=[hypothesis, copy.deepcopy(hypothesis)],
        )

    def test_duplicate_profile_collections_fail_closed(self):
        self.assert_error(
            "profile_contract_mismatch",
            learner_profile=learner(known_languages=["English", "english"]),
        )
        self.assert_error(
            "profile_contract_mismatch",
            learner_profile=learner(goals=["conversation", "conversation"]),
        )

    def test_history_permutation_is_byte_equivalent(self):
        practices = [
            safe_practice(
                "C02",
                1,
                at="2026-07-14T12:00:00.5Z",
                concept=["concept.container_support"],
            ),
            safe_practice(
                "C01",
                2,
                at="2026-07-14T12:00:00Z",
                form=["form.deictic_series_selection"],
            ),
        ]
        lessons = [
            active_lesson(
                "C01", "lesson:audit-permutation-1", at="2026-07-14T13:00:00Z"
            ),
            active_lesson(
                "C02", "lesson:audit-permutation-2", at="2026-07-14T13:00:00.5Z"
            ),
        ]
        hypotheses = [
            transfer_hypothesis(
                "C01",
                [
                    {
                        "language": "English",
                        "pattern_code": "distance_demonstrative_frame",
                        "relation": "possible_bridge",
                    }
                ],
            ),
            transfer_hypothesis(
                "C02",
                [
                    {
                        "language": "Korean",
                        "pattern_code": "container_support_frame",
                        "relation": "alternative_explanation",
                    }
                ],
            ),
        ]
        forward = self.project(
            practices=practices, lessons=lessons, hypotheses=hypotheses
        )
        reversed_projection = self.project(
            practices=list(reversed(practices)),
            lessons=list(reversed(lessons)),
            hypotheses=list(reversed(hypotheses)),
        )
        self.assertEqual(forward, reversed_projection)

    def test_lesson_recency_uses_parsed_time_not_timestamp_text(self):
        all_dimensions = {
            "recognition": observed_dimension(),
            "production": observed_dimension(),
            "interpretation": observed_dimension(),
            "confidence": observed_dimension(),
        }
        older = active_lesson(
            "C02",
            "lesson:audit-whole-second",
            at="2026-07-14T12:00:00Z",
            dimensions=all_dimensions,
        )
        newer = active_lesson(
            "C02",
            "lesson:audit-fractional-second",
            at="2026-07-14T12:00:00.5Z",
            dimensions={},
        )
        projected = self.project(lessons=[older, newer])
        row = next(
            item
            for item in projected["recommendations"]
            if item["candidate_code"] == "C02"
        )
        self.assertEqual(
            row["obligations"]["required_dimension_gaps"],
            [
                "recognition",
                "production",
                "conceptual_interpretation",
                "confidence",
            ],
        )

    def test_future_last_step_cannot_supply_evidence_or_make_older_lesson_latest(self):
        older = stored_lesson("C02", status="active", due=None)
        for dimension in older["dimensions"].values():
            dimension.update(
                {
                    "status": "observed",
                    "observations": 1,
                    "latest_value": 0.9,
                    "latest_evidence_strength": 0.9,
                    "latest_source": "learner_action",
                    "latest_stage_id": "scene_elicitation",
                }
            )
        older.update(
            {
                "lesson_id": "lesson:audit-future-last-step",
                "completed_at": None,
                "review_due_at": None,
                "completion_quality": None,
                "last_step_at": "2026-07-16T12:00:00Z",
                "stage_trace": [
                    trace_step(
                        "lesson:audit-future-last-step",
                        0,
                        "2026-07-16T12:00:00Z",
                        outcome="observed",
                        dimensions={
                            "recognition": observed_dimension(value=0.9, strength=0.9)
                        },
                    )
                ],
                "step_index": 1,
                "current_stage_id": "transfer_detection",
            }
        )
        newer = active_lesson(
            "C02",
            "lesson:audit-newer-bounded",
            at="2026-07-14T12:00:00Z",
            dimensions={
                "recognition": observed_dimension(),
                "production": observed_dimension(),
                "interpretation": observed_dimension(),
                "confidence": observed_dimension(),
            },
        )
        newer["started_at"] = "2026-07-14T11:00:00Z"
        projected = self.project(lessons=[older, newer])
        c02 = next(
            item
            for item in projected["recommendations"]
            if item["candidate_code"] == "C02"
        )
        self.assertEqual(
            c02["obligations"]["required_dimension_gaps"], [],
        )

    def test_lesson_state_and_review_schedule_must_be_consistent(self):
        probes = []

        unknown_status = stored_lesson("C02", status="paused", due=None)
        unknown_status["completed_at"] = None
        unknown_status["completion_quality"] = None
        probes.append(unknown_status)

        active_with_completion = stored_lesson("C02", status="active", due=None)
        active_with_completion["completed_at"] = "2026-07-10T12:10:00Z"
        active_with_completion["completion_quality"] = None
        probes.append(active_with_completion)

        active_with_schedule = stored_lesson("C02", status="active", due=AS_OF)
        active_with_schedule["completed_at"] = None
        active_with_schedule["review_due_at"] = AS_OF
        active_with_schedule["completion_quality"] = None
        probes.append(active_with_schedule)

        completed_before_start = stored_lesson("C02")
        completed_before_start["completed_at"] = "2026-07-09T12:00:00Z"
        probes.append(completed_before_start)

        due_before_completion = stored_lesson("C02")
        due_before_completion["review_due_at"] = "2026-07-10T12:05:00Z"
        probes.append(due_before_completion)

        invalid_quality = stored_lesson("C02")
        invalid_quality["completion_quality"] = "mastered"
        probes.append(invalid_quality)

        for index, probe in enumerate(probes):
            with self.subTest(index=index):
                with self.assertRaises(RecommendationError) as caught:
                    self.project(lessons=[probe])
                self.assertIn(
                    caught.exception.code,
                    {"invalid_lesson_history", "invalid_review_schedule"},
                )

    def test_lesson_selection_identity_matches_baseline_or_adapted_state(self):
        baseline_version = self.profiles["C01"]["card_version"]
        invalid_baseline = {
            "version": "reviewed-v2",
            "baseline_available": baseline_version,
            "proposal_id": None,
            "adaptation_label": "baseline",
            "later_learners_only": False,
            "proven_better": False,
            "linguistic_truth": False,
            "cultural_truth": False,
        }
        self.assert_error(
            "invalid_lesson_selection",
            lesson_selections={"C01": invalid_baseline},
        )

        invalid_adapted = {
            "version": baseline_version,
            "baseline_available": baseline_version,
            "proposal_id": "proposal:c01:reviewed",
            "adaptation_label": "adapted_from_aggregate_evidence",
            "later_learners_only": True,
            "proven_better": False,
            "linguistic_truth": False,
            "cultural_truth": False,
        }
        self.assert_error(
            "invalid_lesson_selection",
            lesson_selections={"C01": invalid_adapted},
        )

    def test_profile_bridge_language_matches_projection_bound(self):
        profile = copy.deepcopy(self.profiles["C01"])
        profile["bridge_explanations"][0]["language"] = "L" * 65
        with self.assertRaises(RecommendationError) as caught:
            validate_recommendation_profile(profile)
        self.assertEqual(caught.exception.code, "invalid_profile")

    def test_late_year_review_math_never_leaks_overflow_error(self):
        late = stored_lesson("C02", due="9999-12-31T12:00:00Z")
        late["completed_at"] = "9999-12-20T12:10:00Z"
        late["started_at"] = "9999-12-20T12:00:00Z"
        for index, trace in enumerate(late["stage_trace"]):
            trace["observed_at"] = "9999-12-20T12:%02d:00Z" % (index + 1)
        late["last_step_at"] = late["stage_trace"][-1]["observed_at"]
        projected = self.project(
            request=request(as_of="9999-12-25T12:00:00Z"),
            lessons=[late],
        )
        c02 = next(
            item
            for item in projected["recommendations"]
            if item["candidate_code"] == "C02"
        )
        self.assertEqual(c02["obligations"]["review"], 1)
        self.assertEqual(
            c02["obligations"]["earliest_unsatisfied_due_at"],
            "9999-12-31T12:00:00Z",
        )

    def test_scalar_history_rows_raise_stable_recommendation_errors(self):
        probes = (
            ("invalid_practice_history", {"practices": [None]}),
            ("invalid_lesson_history", {"lessons": [None]}),
            ("invalid_trajectory_history", {"hypotheses": [None]}),
        )
        for code, updates in probes:
            with self.subTest(code=code):
                self.assert_error(code, **updates)

    def test_service_canonical_unobserved_mastery_is_valid_but_never_satisfies_evidence(self):
        row = safe_practice(
            "C02", 1, at="2026-07-14T12:00:00Z", stage="novel_application"
        )
        row["mastery"] = {
            name: {
                "value": None,
                "evidence_strength": 0,
                "evidence_source": "unobserved",
                "uncertainty": 1.0,
                "source_stage": "novel_application",
                "observed": False,
                "mastery_claimed": False,
            }
            for name in (
                "recognition",
                "production",
                "conceptual_interpretation",
                "confidence",
            )
        }
        projected = self.project(practices=[row])
        c02 = next(
            item
            for item in projected["recommendations"]
            if item["candidate_code"] == "C02"
        )
        self.assertEqual(c02["obligations"]["review"], 0)
        self.assertEqual(c02["obligations"]["misconception"], 0)
        self.assertEqual(c02["obligations"]["evidence_gap"], 2)
        self.assertEqual(
            c02["obligations"]["required_dimension_gaps"],
            [
                "recognition",
                "production",
                "conceptual_interpretation",
                "confidence",
            ],
        )
        retention = next(
            factor for factor in c02["factors"] if factor["name"] == "retention_gain"
        )
        self.assertEqual(
            (retention["value"], retention["uncertainty"]), (0.5, 1.0)
        )

        earlier_observed = safe_practice(
            "C02", 2, at="2026-07-13T12:00:00Z", stage="novel_application"
        )
        preserved = self.project(practices=[earlier_observed, row])
        preserved_c02 = next(
            item
            for item in preserved["recommendations"]
            if item["candidate_code"] == "C02"
        )
        self.assertEqual(
            preserved_c02["obligations"]["required_dimension_gaps"], []
        )

        missing = copy.deepcopy(row)
        missing["event_id"] += ":missing"
        missing["mastery"].pop("confidence")
        self.assert_error("invalid_practice_history", practices=[missing])

        malformed = copy.deepcopy(row)
        malformed["event_id"] += ":malformed"
        malformed["mastery"]["recognition"]["uncertainty"] = 0.9
        self.assert_error("invalid_practice_history", practices=[malformed])

    def test_strict_trace_rejects_copied_steps_and_skipped_evidence(self):
        copied = active_lesson(
            "C02", "lesson:audit-copied-trace", at="2026-07-14T12:00:00Z"
        )
        copied["stage_trace"].append(copy.deepcopy(copied["stage_trace"][0]))
        copied["step_index"] = 2
        copied["current_stage_id"] = "contrast_construal"

        skipped = active_lesson(
            "C02",
            "lesson:audit-skipped-evidence",
            at="2026-07-14T12:00:00Z",
            dimensions={"recognition": observed_dimension()},
        )
        skipped["stage_trace"][0]["outcome"] = "skipped"

        extra = active_lesson(
            "C02", "lesson:audit-extra-trace-field", at="2026-07-14T12:00:00Z"
        )
        extra["stage_trace"][0]["copied_from"] = "another-step"

        invalid_outcome = active_lesson(
            "C02", "lesson:audit-trace-outcome", at="2026-07-14T12:00:00Z"
        )
        invalid_outcome["stage_trace"][0]["outcome"] = "completed"

        oversized_code = active_lesson(
            "C02", "lesson:audit-trace-code-bound", at="2026-07-14T12:00:00Z"
        )
        oversized_code["stage_trace"][0]["outcome"] = "needs_retry"
        oversized_code["stage_trace"][0]["form_errors"] = ["a" * 65]

        for label, candidate in (
            ("copied", copied),
            ("skipped_evidence", skipped),
            ("extra_field", extra),
            ("invalid_outcome", invalid_outcome),
            ("oversized_code", oversized_code),
        ):
            with self.subTest(label=label):
                self.assert_error("invalid_lesson_history", lessons=[candidate])

    def test_error_taxonomy_is_global_across_practices_and_lesson_traces(self):
        form = safe_practice(
            "C01",
            1,
            at="2026-07-14T12:00:00Z",
            form=["taxonomy.shared"],
        )
        concept = safe_practice(
            "C02",
            2,
            at="2026-07-14T12:01:00Z",
            concept=["taxonomy.shared"],
        )
        concept["learner_id"] = "learner:other-taxonomy"
        self.assert_error(
            "invalid_error_taxonomy", practices=[form, concept]
        )

        traced = active_lesson(
            "C02", "lesson:audit-taxonomy", at="2026-07-14T12:02:00Z"
        )
        traced["learner_id"] = "learner:other-taxonomy"
        traced["stage_trace"][0]["outcome"] = "needs_retry"
        traced["stage_trace"][0]["concept_errors"] = ["taxonomy.shared"]
        self.assert_error(
            "invalid_error_taxonomy", practices=[form], lessons=[traced]
        )

    def test_malformed_recommendation_maps_raise_stable_errors(self):
        probes = (
            {"profiles": "not-a-map"},
            {"cards": "not-a-map"},
            {"profiles": {1: self.profiles["C01"]}},
            {"cards": {"C01": None, "C02": self.cards["C02"]}},
        )
        for index, updates in enumerate(probes):
            with self.subTest(index=index):
                self.assert_error("recommendation_content_incomplete", **updates)

    def test_more_than_ten_candidates_remains_projection_schema_compatible(self):
        profiles = {code: load(code) for code in ALL_CODES}
        cards = {code: card(code) for code in ALL_CODES}

        profile_11 = copy.deepcopy(profiles["C10"])
        card_11 = copy.deepcopy(cards["C10"])
        card_id_11 = card_11["identity"]["global_id"] + ":audit-c11"
        profile_11["candidate_code"] = "C11"
        profile_11["card_id"] = card_id_11
        card_11["identity"]["global_id"] = card_id_11
        card_11["labels"][0]["text"] = "Audit-only eleventh candidate"
        profiles["C11"] = profile_11
        cards["C11"] = card_11

        projected = recommend(
            request=request(limit=10),
            profiles=profiles,
            cards=cards,
            learner_profile=learner(),
            practices=[],
            lessons=[],
            hypotheses=[],
            snapshot_digest="e" * 64,
        )
        self.assertEqual(projected["candidate_count"], 11)
        schema = json.loads(
            (ROOT / "schemas" / "recommendation-projection.schema.json").read_text(
                encoding="utf-8"
            )
        )
        maximum = schema["properties"]["candidate_count"].get("maximum")
        self.assertTrue(
            maximum is None or maximum >= projected["candidate_count"],
            "runtime candidate_count must remain legal under the published schema",
        )


class RecommendationCatalogAuditTests(unittest.TestCase):
    def setUp(self):
        self.index = json.loads(
            (ROOT / "data" / "recommendations" / "index.json").read_text(
                encoding="utf-8"
            )
        )
        self.documents = {
            entry["path"]: json.loads(
                (ROOT / "data" / entry["path"]).read_text(encoding="utf-8")
            )
            for entry in self.index["profiles"]
        }
        self.cards = {code: card(code) for code in ALL_CODES}
        self.claims = {
            code: json.loads(
                (ROOT / "data" / "claims" / (code.lower() + ".json")).read_text(
                    encoding="utf-8"
                )
            )
            for code in ALL_CODES
        }
        registry = json.loads(
            (ROOT / "data" / "source-registry.json").read_text(encoding="utf-8")
        )
        self.sources = {
            row["identity"]["global_id"]: row for row in registry["sources"]
        }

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

    def assert_closure_error(self, **updates):
        with self.assertRaises(RecommendationError) as caught:
            self.validate(**updates)
        self.assertEqual(
            caught.exception.code, "recommendation_content_closure_invalid"
        )

    def test_card_claim_and_source_closure_drift_fails_closed(self):
        card_claim_drift = copy.deepcopy(self.cards)
        card_claim_drift["C01"]["graph_refs"]["claim"].pop()

        card_source_drift = copy.deepcopy(self.cards)
        card_source_drift["C01"]["graph_refs"]["source"].pop()

        claim_card_drift = copy.deepcopy(self.claims)
        claim_card_drift["C01"]["card_code"] = "C02"

        duplicate_claim = copy.deepcopy(self.claims)
        duplicate_claim["C01"]["claims"].append(
            copy.deepcopy(duplicate_claim["C01"]["claims"][0])
        )

        source_identity_drift = copy.deepcopy(self.sources)
        source_id = self.claims["C01"]["claims"][0]["evidence"][0]
        source_identity_drift[source_id]["identity"]["global_id"] = (
            source_id + ":wrong-row"
        )

        for label, updates in (
            ("card_claim", {"cards": card_claim_drift}),
            ("card_source", {"cards": card_source_drift}),
            ("claim_card", {"claims": claim_card_drift}),
            ("duplicate_claim", {"claims": duplicate_claim}),
            ("source_identity", {"sources": source_identity_drift}),
        ):
            with self.subTest(label=label):
                self.assert_closure_error(**updates)

    def test_unindexed_profile_document_is_not_silently_ignored(self):
        documents = copy.deepcopy(self.documents)
        documents["recommendations/c99.json"] = copy.deepcopy(
            documents["recommendations/c10.json"]
        )
        self.assert_closure_error(profile_documents=documents)

    def test_catalog_digest_binds_card_claim_and_source_content(self):
        baseline = self.validate()["catalog_digest"]

        changed_card = copy.deepcopy(self.cards)
        changed_card["C01"]["intended_outcome"] += " Audit-visible drift."

        changed_claim = copy.deepcopy(self.claims)
        changed_claim["C01"]["claims"][0]["object"]["text"] += " Audit drift."

        changed_source = copy.deepcopy(self.sources)
        source_id = self.claims["C01"]["claims"][0]["evidence"][0]
        changed_source[source_id]["title"] += " (audit drift)"

        for label, updates in (
            ("card", {"cards": changed_card}),
            ("claim", {"claims": changed_claim}),
            ("source", {"sources": changed_source}),
        ):
            with self.subTest(label=label):
                self.assertNotEqual(baseline, self.validate(**updates)["catalog_digest"])

    def test_scalar_catalog_rows_raise_stable_closure_errors(self):
        bad_cards = copy.deepcopy(self.cards)
        bad_cards["C01"] = None
        bad_claims = copy.deepcopy(self.claims)
        bad_claims["C01"] = None
        bad_sources = copy.deepcopy(self.sources)
        source_id = self.claims["C01"]["claims"][0]["evidence"][0]
        bad_sources[source_id] = None

        for label, updates in (
            ("card", {"cards": bad_cards}),
            ("claim", {"claims": bad_claims}),
            ("source", {"sources": bad_sources}),
        ):
            with self.subTest(label=label):
                self.assert_closure_error(**updates)

    def test_catalog_global_identities_and_card_aliases_are_unique_case_insensitively(self):
        duplicate_cards = copy.deepcopy(self.cards)
        duplicate_documents = copy.deepcopy(self.documents)
        c01_card_id = duplicate_cards["C01"]["identity"]["global_id"]
        duplicate_cards["C02"]["identity"]["global_id"] = c01_card_id
        duplicate_documents["recommendations/c02.json"]["card_id"] = c01_card_id

        duplicate_card_aliases = copy.deepcopy(self.cards)
        duplicate_card_aliases["C02"]["identity"]["native_id"] = (
            duplicate_card_aliases["C01"]["identity"]["native_id"].upper()
        )

        duplicate_claims = copy.deepcopy(self.claims)
        duplicate_claims["C02"]["claims"][0]["identity"]["global_id"] = (
            duplicate_claims["C01"]["claims"][0]["identity"]["global_id"]
        )

        alias_claims = copy.deepcopy(self.claims)
        alias_claims["C02"]["claims"][0]["identity"]["global_id"] = self.cards[
            "C01"
        ]["identity"]["native_id"].upper()

        alias_sources = copy.deepcopy(self.sources)
        old_source_id, source = next(iter(alias_sources.items()))
        source = alias_sources.pop(old_source_id)
        card_alias = self.cards["C01"]["identity"]["native_id"].upper()
        source["identity"]["global_id"] = card_alias
        alias_sources[card_alias] = source

        for label, updates in (
            (
                "duplicate_card",
                {
                    "cards": duplicate_cards,
                    "profile_documents": duplicate_documents,
                },
            ),
            ("duplicate_card_alias", {"cards": duplicate_card_aliases}),
            ("duplicate_claim", {"claims": duplicate_claims}),
            ("claim_card_alias", {"claims": alias_claims}),
            ("source_card_alias", {"sources": alias_sources}),
        ):
            with self.subTest(label=label):
                self.assert_closure_error(**updates)

    def test_scalar_and_heterogeneous_catalog_maps_fail_stably(self):
        probes = (
            {"profile_documents": 7},
            {"cards": {1: self.cards["C01"]}},
            {"claims": "not-a-map"},
            {"sources": {"valid-id": None}},
        )
        for index, updates in enumerate(probes):
            with self.subTest(index=index):
                self.assert_closure_error(**updates)


if __name__ == "__main__":
    unittest.main()
