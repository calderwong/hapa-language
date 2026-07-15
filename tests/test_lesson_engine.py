import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain import (
    LESSON_DIMENSIONS,
    LESSON_STAGE_IDS,
    build_lesson_plan,
    normalize_lesson_observation,
)
from hapa_language.service import HapaLanguageService, ServiceError


ROOT = Path(__file__).resolve().parents[1]


class LessonDomainTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_every_candidate_builds_the_same_scene_first_bounded_contract(self):
        for code in ("C%02d" % number for number in range(1, 11)):
            card = self.service.card(code)["card"]
            first = build_lesson_plan(card)
            second = build_lesson_plan(card)
            self.assertEqual(first, second)
            self.assertEqual(tuple(first["sequence"]), LESSON_STAGE_IDS)
            self.assertEqual(first["stages"][0]["stage_id"], "scene_elicitation")
            self.assertEqual(first["stages"][-1]["stage_id"], "delayed_review_handoff")
            self.assertGreaterEqual(first["duration_minutes"], 3)
            self.assertLessEqual(first["duration_minutes"], 10)
            self.assertEqual(
                sum(stage["estimated_seconds"] for stage in first["stages"]),
                first["estimated_seconds"],
            )
            self.assertFalse(first["english_required"])
            self.assertIsNone(first["pivot_language"])
            self.assertFalse(first["network_required"])
            self.assertFalse(first["camera_required"])
            self.assertFalse(first["microphone_required"])
            self.assertEqual(first["dimensions"], list(LESSON_DIMENSIONS))
            self.assertEqual(first["truth_state"], "candidate_not_accepted_for_teaching")
        c02 = build_lesson_plan(self.service.card("C02")["card"])
        self.assertIn("en", c02["target_languages"])
        self.assertFalse(c02["english_required"])

    def test_observations_are_bounded_coded_and_keep_error_types_separate(self):
        normalized = normalize_lesson_observation(
            "production",
            {
                "outcome": "observed",
                "dimensions": {
                    "recognition": {
                        "value": 0.75,
                        "evidence_strength": 0.5,
                        "source": "learner_action",
                    },
                    "confidence": {
                        "value": 0.4,
                        "evidence_strength": 0.3,
                        "source": "self_report",
                    },
                },
                "form_errors": ["case_marker"],
                "concept_errors": ["agency_transfer"],
                "response_language": "nonverbal",
            },
        )
        self.assertEqual(set(normalized["dimensions"]), {"recognition", "confidence"})
        self.assertEqual(normalized["form_errors"], ["case_marker"])
        self.assertEqual(normalized["concept_errors"], ["agency_transfer"])
        self.assertNotIn("production", normalized["dimensions"])

        for invalid in (
            {"raw_transcript": "private words"},
            {"outcome": "skipped", "dimensions": {"recognition": {"value": 1, "evidence_strength": 1, "source": "learner_action"}}},
            {"outcome": "observed", "dimensions": {"mastery": {"value": 1, "evidence_strength": 1, "source": "learner_action"}}},
            {"outcome": "observed", "dimensions": {"recognition": {"value": float("nan"), "evidence_strength": 1, "source": "learner_action"}}},
            {"outcome": "observed", "dimensions": {"recognition": {"value": 1, "evidence_strength": float("inf"), "source": "learner_action"}}},
            {"outcome": "observed", "form_errors": ["A free-form sentence"]},
        ):
            with self.assertRaises(ContractError):
                normalize_lesson_observation("production", invalid)
        with self.assertRaises(ContractError):
            normalize_lesson_observation(
                "forms", {"contribution_intent": "draft_requested"}
            )


class LessonServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.state_root
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _observation(self, stage_id):
        if stage_id == "scene_elicitation":
            return {
                "outcome": "observed",
                "dimensions": {
                    "recognition": {"value": 0.6, "evidence_strength": 0.5, "source": "learner_action"},
                    "interpretation": {"value": 0.5, "evidence_strength": 0.4, "source": "learner_action"},
                    "confidence": {"value": 0.4, "evidence_strength": 0.3, "source": "self_report"},
                },
                "response_language": "ja",
            }
        if stage_id == "contrast_construal":
            return {"outcome": "observed", "concept_errors": ["construal_transfer"]}
        if stage_id == "forms":
            return {"outcome": "needs_retry", "form_errors": ["case_marker"]}
        if stage_id == "production":
            return {
                "outcome": "observed",
                "dimensions": {
                    "production": {"value": 0.55, "evidence_strength": 0.5, "source": "learner_action"}
                },
                "response_language": "nonverbal",
            }
        if stage_id == "contribution_invitation":
            return {"outcome": "observed", "contribution_intent": "draft_requested"}
        return {"outcome": "observed"}

    def test_full_flow_is_resumable_append_only_truthful_and_private(self):
        command = {
            "card_id": "C01",
            "learner_id": "learner:lesson",
            "lesson_id": "lesson:service-flow",
        }
        started = self.service.lesson_start(command, "lesson.service.start")
        replay = self.service.lesson_start(command, "lesson.service.start")
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(started["lesson"]["lesson_id"], replay["lesson"]["lesson_id"])
        lesson = started["lesson"]
        self.assertEqual(lesson["privacy_class"], "private_learner")
        self.assertEqual(lesson["export_class"], "never")
        self.assertEqual(lesson["current_stage_id"], "scene_elicitation")
        self.assertEqual(len(lesson["stages"]), 9)

        with self.assertRaises(ServiceError) as early:
            self.service.lesson_complete(
                {"lesson_id": lesson["lesson_id"], "expected_version": 1},
                "lesson.service.complete.early",
            )
        self.assertEqual(early.exception.code, "lesson_incomplete")

        previous_trace = []
        for index, stage_id in enumerate(LESSON_STAGE_IDS):
            stepped = self.service.lesson_step(
                {
                    "lesson_id": lesson["lesson_id"],
                    "step": stage_id,
                    "expected_version": lesson["version"],
                    "observation": self._observation(stage_id),
                },
                "lesson.service.step.%d" % index,
            )
            lesson = stepped["lesson"]
            self.assertEqual(lesson["stage_trace"][:-1], previous_trace)
            previous_trace = json.loads(json.dumps(lesson["stage_trace"]))
            resumed = self.service.lesson(lesson["lesson_id"])
            self.assertEqual(resumed["resume"]["expected_version"], lesson["version"])
            self.assertEqual(resumed["resume"]["step_index"], index + 1)

        self.assertEqual(set(lesson["dimensions"]), set(LESSON_DIMENSIONS))
        self.assertTrue(all(row["status"] == "observed" for row in lesson["dimensions"].values()))
        self.assertEqual(lesson["error_summary"]["form"], {"case_marker": 1})
        self.assertEqual(lesson["error_summary"]["concept"], {"construal_transfer": 1})
        self.assertEqual(
            lesson["contribution_intent"]["effect"],
            "none_candidate_proposal_not_created",
        )
        self.assertEqual(self.service.contributions()["count"], 0)
        self.assertTrue(self.service.lesson(lesson["lesson_id"])["resume"]["can_complete"])

        completed = self.service.lesson_complete(
            {"lesson_id": lesson["lesson_id"], "expected_version": lesson["version"]},
            "lesson.service.complete",
        )["lesson"]
        self.assertEqual(completed["completion_quality"], "completed_with_evidence")
        self.assertFalse(completed["completion_summary"]["mastery_claimed"])
        self.assertEqual(completed["delayed_review"]["status"], "scheduled")
        self.assertEqual(completed["delayed_review"]["dimensions"], list(LESSON_DIMENSIONS))
        self.assertEqual(self.service.reviews("learner:lesson")["count"], 1)

        restarted = HapaLanguageService(data_root=ROOT / "data", state_root=self.state_root)
        saved = restarted.lesson(completed["lesson_id"])
        self.assertEqual(saved["lesson"], completed)
        self.assertFalse(saved["resume"]["can_step"])
        self.assertFalse(saved["resume"]["can_complete"])
        self.assertEqual(len(restarted.storage.events("private")), 11)
        self.assertEqual(restarted.storage.events("public"), [])
        exported = json.dumps(restarted.export_jsonld(), ensure_ascii=False)
        self.assertNotIn("learner:lesson", exported)
        self.assertNotIn(completed["lesson_id"], exported)

    def test_order_versions_ids_and_observations_fail_closed_without_leaks(self):
        started = self.service.lesson_start(
            {"card_id": "C01", "lesson_id": "lesson:guarded"},
            "lesson.guarded.start",
        )["lesson"]
        with self.assertRaises(ServiceError) as mismatch:
            self.service.lesson_step(
                {"lesson_id": started["lesson_id"], "step": "forms"},
                "lesson.guarded.order",
            )
        self.assertEqual(mismatch.exception.code, "lesson_step_mismatch")
        with self.assertRaises(ServiceError) as stale:
            self.service.lesson_step(
                {"lesson_id": started["lesson_id"], "expected_version": 9},
                "lesson.guarded.stale",
            )
        self.assertEqual(stale.exception.code, "stale_version")
        with self.assertRaises(ServiceError) as invalid_version:
            self.service.lesson_step(
                {"lesson_id": started["lesson_id"], "expected_version": True},
                "lesson.guarded.bool-version",
            )
        self.assertEqual(invalid_version.exception.code, "invalid_request")

        canary = "PRIVATE-CANARY-LESSON-WORDS"
        before = len(self.service.storage.events("private"))
        with self.assertRaises(ServiceError) as raw:
            self.service.lesson_step(
                {
                    "lesson_id": started["lesson_id"],
                    "observation": {"raw_transcript": canary},
                },
                "lesson.guarded.raw",
            )
        self.assertEqual(raw.exception.code, "invalid_lesson_observation")
        self.assertNotIn(canary, raw.exception.message)
        self.assertEqual(len(self.service.storage.events("private")), before)
        self.assertNotIn(canary, json.dumps(self.service.lesson(started["lesson_id"])))

        with self.assertRaises(ServiceError) as collision:
            self.service.lesson_start(
                {"card_id": "C02", "lesson_id": started["lesson_id"]},
                "lesson.guarded.collision",
            )
        self.assertEqual(collision.exception.code, "lesson_exists")
        with self.assertRaises(ServiceError) as unsafe_id:
            self.service.lesson("lesson/../../private")
        self.assertEqual(unsafe_id.exception.code, "invalid_request")

    def test_concurrent_steps_cannot_overwrite_the_same_resume_version(self):
        lesson = self.service.lesson_start(
            {"card_id": "C01", "lesson_id": "lesson:concurrent"},
            "lesson.concurrent.start",
        )["lesson"]
        original_mutate = self.service._mutate
        barrier = threading.Barrier(2)

        def synchronized_mutate(*args, **kwargs):
            if args and args[0] == "lesson.step_recorded":
                barrier.wait(timeout=3)
            return original_mutate(*args, **kwargs)

        self.service._mutate = synchronized_mutate

        def advance(key):
            try:
                result = self.service.lesson_step(
                    {
                        "lesson_id": lesson["lesson_id"],
                        "step": "scene_elicitation",
                        "expected_version": 1,
                    },
                    key,
                )
                return result["lesson"]["version"]
            except ServiceError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(advance, ("lesson.concurrent.a", "lesson.concurrent.b")), key=str)
        self.assertEqual(outcomes, [2, "stale_version"])
        saved = self.service.lesson(lesson["lesson_id"])["lesson"]
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["step_index"], 1)
        self.assertEqual(len(saved["stage_trace"]), 1)
        self.assertEqual(len(self.service.storage.events("private")), 2)


if __name__ == "__main__":
    unittest.main()
