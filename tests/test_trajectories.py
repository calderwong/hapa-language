import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain.learning import LEARNER_EVENT_SCHEMA, TRAJECTORY_STAGE_ORDER
from hapa_language.domain.trajectories import (
    TRAJECTORY_ORDERING_RULE,
    TRAJECTORY_PROJECTION_FIELDS,
    TRAJECTORY_PROJECTION_SCHEMA,
    TRANSFER_HYPOTHESIS_FIELDS,
    TRANSFER_HYPOTHESIS_SCHEMA,
    project_learning_trajectory,
    revise_transfer_hypothesis,
    validate_transfer_hypothesis,
)


ROOT = Path(__file__).resolve().parents[1]
CANARY = "HAPA_PRIVATE_TRAJECTORY_CANARY"


def mastery(stage):
    return {
        name: {
            "value": 0.75,
            "evidence_strength": 0.7,
            "evidence_source": "learner_action",
            "uncertainty": 0.3,
            "source_stage": stage,
            "observed": True,
            "mastery_claimed": False,
        }
        for name in ("recognition", "production", "conceptual_interpretation", "confidence")
    }


def practice_event(
    card_id,
    stage,
    index,
    *,
    learner_id="learner:trajectory",
    lesson_id="lesson:trajectory",
    lesson_version="lesson-v1",
    observed_at=None,
    event_id=None,
    form_errors=None,
    concept_errors=None,
):
    is_error = stage == "error_or_hesitation"
    return {
        "schema_version": LEARNER_EVENT_SCHEMA,
        "event_id": event_id or "practice:%02d" % index,
        "learner_id": learner_id,
        "card_id": card_id,
        "lesson_id": lesson_id,
        "lesson_version": lesson_version,
        "stage": stage,
        "observed_at": observed_at or "2026-07-14T12:%02d:00Z" % index,
        "attempt": {
            "cue_id": "trajectory.%s" % stage,
            "response_mode": "typed",
            "response_present": True,
            "intervention": {
                "kind": "contrast.frame" if stage == "intervention" else "none",
                "applied": stage == "intervention",
            },
            "outcome": "partial" if stage in {"initial_interpretation", "error_or_hesitation"} else "successful",
        },
        "feedback": {
            "codes": ["feedback.coded"],
            "form_errors": (
                ["form.clitic_role"] if is_error else []
            ) if form_errors is None else form_errors,
            "concept_errors": (
                ["concept.agent_frame_import"] if is_error else []
            ) if concept_errors is None else concept_errors,
        },
        "mastery": mastery(stage),
        "private_evidence": {
            "raw_transcript": CANARY,
            "raw_audio": "private://audio-never-project",
            "hesitation_pattern": [2, 1],
        },
        "consent": {
            "contribution": {"allowed": False, "scope": [], "recorded_at": None, "revoked_at": None},
            "aggregate_research": {"allowed": False, "scope": [], "recorded_at": None, "revoked_at": None},
        },
        "retention": {
            "policy": "local_until_deleted",
            "delete_after": None,
            "withdrawal_state": "active",
        },
        "privacy_class": "private_learner",
        "export_class": "never",
        "extensions": {},
    }


def hypothesis(card_id, evidence_id, **updates):
    value = {
        "schema_version": TRANSFER_HYPOTHESIS_SCHEMA,
        "hypothesis_id": "hypothesis:c05:1",
        "learner_id": "learner:trajectory",
        "card_id": card_id,
        "lesson_id": "lesson:trajectory",
        "target_language": "Italiano",
        "concept_domain": "participant_perspective",
        "statement_code": "possible_agent_frame_import",
        "known_language_patterns": [
            {
                "language": "English",
                "pattern_code": "agent_subject_frame",
                "relation": "possible_interference",
            }
        ],
        "status": "candidate",
        "learner_position": "unreviewed",
        "confidence": 0.45,
        "evidence_ids": [evidence_id],
        "counterevidence_ids": [],
        "revision_of": None,
        "recorded_at": "2026-07-14T12:04:00Z",
        "truth_status": "revisable_hypothesis_not_personal_fact",
        "privacy_class": "private_learner",
        "export_class": "never",
        "extensions": {},
    }
    value.update(updates)
    return value


def complete_cross_session_events(card_id):
    rows = []
    for index, stage in enumerate(TRAJECTORY_STAGE_ORDER):
        if index < 6:
            lesson_id, lesson_version, day = "lesson:trajectory", "lesson-v1", 14
        elif index == 6:
            lesson_id, lesson_version, day = "lesson:transfer", "lesson-v1", 15
        elif index == 7:
            lesson_id, lesson_version, day = "lesson:review", "lesson-v2", 17
        else:
            lesson_id, lesson_version, day = "lesson:daily-life", "lesson-v2", 20
        rows.append(
            practice_event(
                card_id,
                stage,
                index,
                lesson_id=lesson_id,
                lesson_version=lesson_version,
                observed_at="2026-07-%02dT12:%02d:00Z" % (day, index),
            )
        )
    return rows


class TrajectoryContractTests(unittest.TestCase):
    def test_hypothesis_confidence_fails_closed_outside_unit_interval(self):
        base = hypothesis("card:c05", "practice:01")
        for confidence in (-0.01, 1.01, float("inf"), float("nan")):
            invalid = copy.deepcopy(base)
            invalid["confidence"] = confidence
            with self.assertRaises(ContractError):
                validate_transfer_hypothesis(invalid)

    @classmethod
    def setUpClass(cls):
        cls.c01 = json.loads((ROOT / "data" / "cards" / "c01.json").read_text(encoding="utf-8"))
        cls.c05 = json.loads((ROOT / "data" / "cards" / "c05.json").read_text(encoding="utf-8"))
        cls.c01_id = cls.c01["identity"]["global_id"]
        cls.c05_id = cls.c05["identity"]["global_id"]

    def test_mi_manchi_complete_path_crosses_sessions_without_raw_evidence(self):
        events = complete_cross_session_events(self.c05_id)
        transfer = hypothesis(self.c05_id, "practice:03")
        projection = project_learning_trajectory(
            list(reversed(events)),
            [transfer],
            known_languages=["日本語", "English"],
            target_language="Italiano",
        )

        self.assertIn("Mi manchi", self.c05["labels"][0]["text"])
        self.assertIn("backwards English", self.c05["mechanics"]["preserve_note"])
        self.assertEqual(projection["schema_version"], TRAJECTORY_PROJECTION_SCHEMA)
        self.assertEqual(projection["trajectory"]["ordering_rule"], TRAJECTORY_ORDERING_RULE)
        self.assertEqual(projection["trajectory"]["observed_stages"], list(TRAJECTORY_STAGE_ORDER))
        self.assertEqual(projection["trajectory"]["ordered_prefix"], list(TRAJECTORY_STAGE_ORDER))
        self.assertEqual(projection["trajectory"]["coverage"], 1.0)
        self.assertTrue(projection["trajectory"]["complete_stage_set"])
        self.assertTrue(projection["trajectory"]["complete_ordered_path"])
        self.assertEqual(projection["trajectory"]["path_status"], "complete_ordered")
        self.assertEqual(
            projection["lesson_ids"],
            ["lesson:daily-life", "lesson:review", "lesson:trajectory", "lesson:transfer"],
        )
        self.assertEqual(projection["lesson_versions"], ["lesson-v1", "lesson-v2"])
        self.assertEqual(projection["errors"]["form"], [{"event_id": "practice:03", "code": "form.clitic_role"}])
        self.assertEqual(
            projection["errors"]["conceptual_framing"],
            [{"event_id": "practice:03", "code": "concept.agent_frame_import"}],
        )
        self.assertEqual(
            projection["transfer_hypotheses"][0]["evidence_error_domains"],
            ["conceptual_framing", "linguistic_form"],
        )
        self.assertTrue(projection["truth"]["transfer_is_hypothesis"])
        self.assertFalse(projection["truth"]["personal_fact_claimed"])
        self.assertFalse(projection["truth"]["independent_verification_claimed"])
        self.assertIsNone(projection["pivot_language"])
        rendered = json.dumps(projection, ensure_ascii=False)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("private://audio-never-project", rendered)
        self.assertTrue(all("private_evidence" not in event for event in projection["events"]))
        self.assertTrue(all("source_stage" in row for event in projection["events"] for row in event["dimensions"].values()))

    def test_canonical_timestamps_accept_every_permitted_fraction_width(self):
        for fraction in ("1", "12", "1234", "12345"):
            value = hypothesis(
                self.c05_id,
                "practice:03",
                hypothesis_id="hypothesis:fraction:%s" % fraction,
                recorded_at="2026-07-14T12:04:00.%sZ" % fraction,
            )
            self.assertEqual(
                validate_transfer_hypothesis(value)["recorded_at"],
                "2026-07-14T12:04:00.%sZ" % fraction,
            )
        invalid = hypothesis(
            self.c05_id,
            "practice:03",
            hypothesis_id="hypothesis:fraction:invalid-calendar",
            recorded_at="2026-02-30T12:04:00.12Z",
        )
        with self.assertRaises(ContractError) as caught:
            validate_transfer_hypothesis(invalid)
        self.assertIn("$.recorded_at", str(caught.exception))

    def test_all_nine_stage_names_out_of_order_are_not_called_complete(self):
        events = [
            practice_event(
                self.c05_id,
                stage,
                index,
                observed_at="2026-07-14T12:%02d:00Z" % index,
            )
            for index, stage in enumerate(reversed(TRAJECTORY_STAGE_ORDER))
        ]
        projection = project_learning_trajectory(
            events,
            [],
            known_languages=[],
            target_language="Italiano",
        )
        self.assertTrue(projection["trajectory"]["complete_stage_set"])
        self.assertFalse(projection["trajectory"]["complete_ordered_path"])
        self.assertEqual(projection["trajectory"]["path_status"], "all_stages_out_of_order")
        self.assertEqual(projection["trajectory"]["ordered_prefix"], ["initial_interpretation"])
        self.assertEqual(projection["trajectory"]["next_expected_stage"], "confidence")

    def test_deixis_preserves_plural_unranked_background_and_revisable_bridge(self):
        error = practice_event(
            self.c01_id,
            "error_or_hesitation",
            1,
            form_errors=[],
            concept_errors=["concept.two_way_deixis_import"],
        )
        revised = practice_event(self.c01_id, "revised_interpretation", 2)
        bridge = hypothesis(
            self.c01_id,
            "practice:01",
            hypothesis_id="hypothesis:c01:1",
            target_language="日本語",
            concept_domain="spatial_deixis",
            statement_code="possible_two_way_to_three_way_transfer",
            known_language_patterns=[
                {
                    "language": "English",
                    "pattern_code": "two_way_demonstrative_model",
                    "relation": "possible_interference",
                },
                {
                    "language": "Bahasa Indonesia",
                    "pattern_code": "learner_declared_deixis_bridge",
                    "relation": "possible_bridge",
                },
            ],
        )
        projection = project_learning_trajectory(
            [revised, error],
            [bridge],
            known_languages=["English", "Bahasa Indonesia"],
            target_language="日本語",
        )
        self.assertIn("ko/so/a", self.c01["labels"][0]["text"])
        self.assertIn("do not force", self.c01["mechanics"]["preserve_note"])
        self.assertEqual(projection["known_languages"], ["Bahasa Indonesia", "English"])
        self.assertTrue(projection["truth"]["known_languages_are_plural_not_primary"])
        self.assertIsNone(projection["pivot_language"])
        self.assertEqual(
            projection["transfer_hypotheses"][0]["truth_status"],
            "revisable_hypothesis_not_personal_fact",
        )
        self.assertEqual(
            projection["transfer_hypotheses"][0]["evidence_error_domains"],
            ["conceptual_framing"],
        )

    def test_no_declared_known_language_is_allowed_when_no_transfer_is_inferred(self):
        projection = project_learning_trajectory(
            [practice_event(self.c05_id, "attempt", 1)],
            [],
            known_languages=[],
            target_language="Italiano",
        )
        self.assertEqual(projection["known_languages"], [])
        self.assertEqual(projection["transfer_hypotheses"], [])
        self.assertEqual(projection["hypothesis_lineage"], {"independent_root_ids": [], "current_head_ids": []})
        self.assertIsNone(projection["pivot_language"])

    def test_projection_is_deterministic_under_input_permutations(self):
        events = complete_cross_session_events(self.c05_id)
        events[1]["observed_at"] = events[0]["observed_at"]
        alternative = hypothesis(
            self.c05_id,
            "practice:03",
            hypothesis_id="hypothesis:c05:alternative",
            statement_code="possible_local_role_mapping_gap",
            known_language_patterns=[
                {
                    "language": "日本語",
                    "pattern_code": "learner_declared_experiencer_bridge",
                    "relation": "alternative_explanation",
                }
            ],
            recorded_at="2026-07-14T12:05:00Z",
        )
        primary = hypothesis(self.c05_id, "practice:03")
        left = project_learning_trajectory(
            events,
            [alternative, primary],
            known_languages=["日本語", "English"],
            target_language="Italiano",
        )
        right = project_learning_trajectory(
            list(reversed(events)),
            [primary, alternative],
            known_languages=["English", "日本語"],
            target_language="Italiano",
        )
        self.assertEqual(left, right)
        self.assertEqual([event["sequence_index"] for event in left["events"]], list(range(9)))
        self.assertEqual([event["event_id"] for event in left["events"][:2]], ["practice:00", "practice:01"])
        self.assertEqual(
            left["hypothesis_lineage"]["independent_root_ids"],
            ["hypothesis:c05:1", "hypothesis:c05:alternative"],
        )

    def test_append_only_revision_lineage_has_one_head_and_terminal_states(self):
        events = complete_cross_session_events(self.c05_id)
        original = hypothesis(self.c05_id, "practice:03", lesson_id=None)
        revised = hypothesis(
            self.c05_id,
            "practice:03",
            hypothesis_id="hypothesis:c05:2",
            status="revised",
            learner_position="disputed",
            revision_of="hypothesis:c05:1",
            confidence=0.2,
            counterevidence_ids=["practice:07"],
            recorded_at="2026-07-18T12:00:00Z",
            lesson_id=None,
        )
        rejected = hypothesis(
            self.c05_id,
            "practice:03",
            hypothesis_id="hypothesis:c05:3",
            status="rejected",
            learner_position="rejected",
            revision_of="hypothesis:c05:2",
            confidence=0.0,
            counterevidence_ids=["practice:07", "practice:08"],
            recorded_at="2026-07-21T12:00:00Z",
            lesson_id=None,
        )
        self.assertEqual(revise_transfer_hypothesis(original, revised)["status"], "revised")
        self.assertEqual(revise_transfer_hypothesis(revised, rejected)["status"], "rejected")
        projection = project_learning_trajectory(
            events,
            [rejected, original, revised],
            known_languages=["English"],
            target_language="Italiano",
        )
        self.assertEqual(
            [row["hypothesis_id"] for row in projection["transfer_hypotheses"]],
            ["hypothesis:c05:1", "hypothesis:c05:2", "hypothesis:c05:3"],
        )
        self.assertEqual(projection["hypothesis_lineage"]["independent_root_ids"], ["hypothesis:c05:1"])
        self.assertEqual(projection["hypothesis_lineage"]["current_head_ids"], ["hypothesis:c05:3"])
        self.assertEqual(
            [row["lineage"]["revision_depth"] for row in projection["transfer_hypotheses"]],
            [0, 1, 2],
        )
        with self.assertRaisesRegex(ContractError, "terminal_hypothesis"):
            revise_transfer_hypothesis(
                rejected,
                {
                    **rejected,
                    "hypothesis_id": "hypothesis:c05:4",
                    "status": "revised",
                    "learner_position": "disputed",
                    "revision_of": "hypothesis:c05:3",
                    "recorded_at": "2026-07-22T12:00:00Z",
                },
            )

    def test_lineage_rejects_missing_parent_fork_cycle_and_nonincreasing_time(self):
        event = practice_event(self.c05_id, "error_or_hesitation", 3)
        original = hypothesis(self.c05_id, "practice:03")
        revision = hypothesis(
            self.c05_id,
            "practice:03",
            hypothesis_id="hypothesis:c05:2",
            status="revised",
            learner_position="disputed",
            revision_of="hypothesis:c05:1",
            recorded_at="2026-07-14T12:05:00Z",
        )
        with self.assertRaisesRegex(ContractError, "lineage_missing_parent"):
            project_learning_trajectory(
                [event],
                [revision],
                known_languages=["English"],
                target_language="Italiano",
            )
        fork = {**revision, "hypothesis_id": "hypothesis:c05:fork", "recorded_at": "2026-07-14T12:06:00Z"}
        with self.assertRaisesRegex(ContractError, "lineage_fork"):
            project_learning_trajectory(
                [event],
                [original, revision, fork],
                known_languages=["English"],
                target_language="Italiano",
            )
        cycle_one = {
            **revision,
            "hypothesis_id": "hypothesis:c05:cycle1",
            "revision_of": "hypothesis:c05:cycle2",
        }
        cycle_two = {
            **revision,
            "hypothesis_id": "hypothesis:c05:cycle2",
            "revision_of": "hypothesis:c05:cycle1",
        }
        with self.assertRaisesRegex(ContractError, "lineage_cycle"):
            project_learning_trajectory(
                [event],
                [cycle_one, cycle_two],
                known_languages=["English"],
                target_language="Italiano",
            )
        not_later = {**revision, "recorded_at": original["recorded_at"]}
        with self.assertRaisesRegex(ContractError, "revision_time"):
            revise_transfer_hypothesis(original, not_later)

    def test_evidence_must_resolve_in_time_and_declared_lesson_scope(self):
        base = practice_event(self.c05_id, "error_or_hesitation", 3)
        review = practice_event(
            self.c05_id,
            "delayed_recall",
            7,
            lesson_id="lesson:review",
            observed_at="2026-07-17T12:07:00Z",
            form_errors=[],
            concept_errors=["concept.agent_frame_import"],
        )
        wrong_lesson = hypothesis(
            self.c05_id,
            "practice:07",
            recorded_at="2026-07-18T12:00:00Z",
        )
        with self.assertRaisesRegex(ContractError, "hypothesis_lesson_scope"):
            project_learning_trajectory(
                [base, review],
                [wrong_lesson],
                known_languages=["English"],
                target_language="Italiano",
            )
        cross_session = {**wrong_lesson, "lesson_id": None}
        projection = project_learning_trajectory(
            [base, review],
            [cross_session],
            known_languages=["English"],
            target_language="Italiano",
        )
        self.assertIsNone(projection["transfer_hypotheses"][0]["lesson_id"])

        future = hypothesis(
            self.c05_id,
            "practice:07",
            lesson_id=None,
            recorded_at="2026-07-16T12:00:00Z",
        )
        with self.assertRaisesRegex(ContractError, "future_evidence"):
            project_learning_trajectory(
                [base, review],
                [future],
                known_languages=["English"],
                target_language="Italiano",
            )

    def test_interference_requires_coded_error_and_taxonomies_cannot_overlap(self):
        attempt = practice_event(self.c05_id, "attempt", 1)
        with self.assertRaisesRegex(ContractError, "interference_evidence"):
            project_learning_trajectory(
                [attempt],
                [hypothesis(self.c05_id, "practice:01")],
                known_languages=["English"],
                target_language="Italiano",
            )
        blurred = practice_event(
            self.c05_id,
            "error_or_hesitation",
            3,
            form_errors=["error.same"],
            concept_errors=["error.same"],
        )
        with self.assertRaisesRegex(ContractError, "error_taxonomy"):
            project_learning_trajectory(
                [blurred],
                [],
                known_languages=[],
                target_language="Italiano",
            )
        form_event = practice_event(
            self.c05_id,
            "error_or_hesitation",
            4,
            form_errors=["taxonomy.cross_event"],
            concept_errors=[],
        )
        concept_event = practice_event(
            self.c05_id,
            "revised_interpretation",
            5,
            form_errors=[],
            concept_errors=["taxonomy.cross_event"],
        )
        with self.assertRaisesRegex(ContractError, "error_taxonomy"):
            project_learning_trajectory(
                [form_event, concept_event],
                [],
                known_languages=[],
                target_language="Italiano",
            )

    def test_scope_truth_state_identifiers_and_private_export_are_strict(self):
        event = practice_event(self.c05_id, "error_or_hesitation", 3)
        with self.assertRaisesRegex(ContractError, "known_language_scope"):
            project_learning_trajectory(
                [event],
                [hypothesis(self.c05_id, "practice:03")],
                known_languages=["Español"],
                target_language="Italiano",
            )
        with self.assertRaisesRegex(ContractError, "trajectory_evidence"):
            project_learning_trajectory(
                [event],
                [hypothesis(self.c05_id, "practice:missing")],
                known_languages=["English"],
                target_language="Italiano",
            )
        with self.assertRaisesRegex(ContractError, "identifier"):
            validate_transfer_hypothesis(hypothesis(self.c05_id, "raw evidence is not an id"))
        with self.assertRaisesRegex(ContractError, "learner_position"):
            validate_transfer_hypothesis(
                hypothesis(self.c05_id, "practice:03", status="rejected", learner_position="confirmed")
            )
        with self.assertRaisesRegex(ContractError, "truth_status"):
            validate_transfer_hypothesis(
                hypothesis(self.c05_id, "practice:03", truth_status="verified_fact_about_learner")
            )
        with self.assertRaisesRegex(ContractError, "private_export"):
            validate_transfer_hypothesis(
                hypothesis(self.c05_id, "practice:03", export_class="public_feed")
            )

    def test_committed_schema_has_exact_runtime_input_and_projection_shapes(self):
        schema = json.loads((ROOT / "schemas" / "trajectory.schema.json").read_text(encoding="utf-8"))
        projection_schema = schema["$defs"]["learningTrajectoryProjection"]
        self.assertEqual(schema["$id"], TRANSFER_HYPOTHESIS_SCHEMA)
        self.assertEqual(set(schema["required"]), set(TRANSFER_HYPOTHESIS_FIELDS))
        self.assertEqual(set(schema["properties"]), set(TRANSFER_HYPOTHESIS_FIELDS))
        self.assertEqual(set(projection_schema["required"]), set(TRAJECTORY_PROJECTION_FIELDS))
        self.assertEqual(set(projection_schema["properties"]), set(TRAJECTORY_PROJECTION_FIELDS))
        self.assertEqual(schema["properties"]["truth_status"]["const"], "revisable_hypothesis_not_personal_fact")
        self.assertEqual(schema["properties"]["privacy_class"]["const"], "private_learner")
        self.assertEqual(schema["properties"]["export_class"]["enum"], ["never", "private_backup"])
        self.assertEqual(projection_schema["properties"]["schema_version"]["const"], TRAJECTORY_PROJECTION_SCHEMA)
        self.assertEqual(projection_schema["properties"]["pivot_language"]["type"], "null")
        self.assertEqual(projection_schema["properties"]["export_class"]["const"], "never")
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(projection_schema["additionalProperties"])

        projection = project_learning_trajectory(
            [practice_event(self.c05_id, "attempt", 1)],
            [],
            known_languages=[],
            target_language="Italiano",
        )
        self.assertEqual(set(projection), set(projection_schema["required"]))
        event_schema = schema["$defs"]["projectedEvent"]
        self.assertEqual(set(projection["events"][0]), set(event_schema["required"]))
        trajectory_schema = schema["$defs"]["trajectorySummary"]
        self.assertEqual(set(projection["trajectory"]), set(trajectory_schema["required"]))
        truth_schema = schema["$defs"]["truthBoundary"]
        self.assertEqual(set(projection["truth"]), set(truth_schema["required"]))


if __name__ == "__main__":
    unittest.main()
