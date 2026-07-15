import io
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.cli import main
from hapa_language.domain import LESSON_STAGE_IDS
from hapa_language.service import HapaLanguageService


ROOT = Path(__file__).resolve().parents[1]


class LessonCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"

    def tearDown(self):
        self.temporary.cleanup()

    def invoke(self, *arguments, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            ["--state-root", str(self.state_root), *arguments],
            stdin=io.StringIO(stdin),
            stdout=stdout,
            stderr=stderr,
        )
        rendered = stdout.getvalue() or stderr.getvalue()
        self.assertTrue(rendered)
        self.assertEqual(rendered.count("\n"), 1)
        return code, json.loads(rendered), stdout.getvalue(), stderr.getvalue()

    def service(self):
        return HapaLanguageService(data_root=ROOT / "data", state_root=self.state_root)

    def test_json_cli_show_dry_run_and_mutations_share_the_service_contract(self):
        start_command = {
            "card_id": "C01",
            "learner_id": "learner:cli-engine",
            "lesson_id": "lesson:cli-engine",
        }
        code, started, _, _ = self.invoke(
            "lesson",
            "start",
            "--json",
            json.dumps(start_command),
            "--idempotency-key",
            "lesson.cli.start",
        )
        self.assertEqual(code, 0)
        lesson = started["lesson"]
        self.assertEqual(tuple(lesson["sequence"]), LESSON_STAGE_IDS)

        code, shown, _, _ = self.invoke(
            "lesson", "show", "--lesson-id", lesson["lesson_id"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(shown, self.service().lesson(lesson["lesson_id"]))
        self.assertEqual(shown["resume"]["expected_version"], 1)

        observation = {
            "outcome": "observed",
            "dimensions": {
                "recognition": {
                    "value": 0.5,
                    "evidence_strength": 0.4,
                    "source": "learner_action",
                }
            },
            "response_language": "ja",
        }
        before = len(self.service().storage.events("private"))
        code, planned, _, _ = self.invoke(
            "lesson",
            "step",
            "--lesson-id",
            lesson["lesson_id"],
            "--step",
            "scene_elicitation",
            "--expected-version",
            "1",
            "--observation",
            json.dumps(observation),
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertTrue(planned["dry_run"])
        self.assertEqual(planned["plan"]["step_index"], 1)
        self.assertEqual(planned["plan"]["current_stage_id"], "transfer_detection")
        self.assertNotIn("dimensions", planned["plan"])
        self.assertNotIn("response_language", json.dumps(planned))
        self.assertEqual(len(self.service().storage.events("private")), before)

        step_command = {
            "lesson_id": lesson["lesson_id"],
            "step": "scene_elicitation",
            "expected_version": 1,
            "observation": observation,
        }
        args = (
            "lesson",
            "step",
            "--json",
            json.dumps(step_command),
            "--idempotency-key",
            "lesson.cli.step.0",
        )
        code, stepped, _, _ = self.invoke(*args)
        self.assertEqual(code, 0)
        self.assertEqual(stepped["lesson"], self.service().lesson(lesson["lesson_id"])["lesson"])
        self.assertEqual(stepped["lesson"]["dimensions"]["recognition"]["status"], "observed")
        code, replay, _, _ = self.invoke(*args)
        self.assertEqual(code, 0)
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(replay["lesson"], stepped["lesson"])

    def test_errors_never_echo_raw_content_and_completion_requires_all_stages(self):
        code, started, _, _ = self.invoke(
            "lesson",
            "start",
            "--card-id",
            "C01",
            "--lesson-id",
            "lesson:cli-guarded",
            "--idempotency-key",
            "lesson.cli.guarded.start",
        )
        self.assertEqual(code, 0)
        lesson = started["lesson"]

        code, early, _, _ = self.invoke(
            "lesson",
            "complete",
            "--lesson-id",
            lesson["lesson_id"],
            "--expected-version",
            "1",
            "--idempotency-key",
            "lesson.cli.guarded.early",
        )
        self.assertEqual(code, 1)
        self.assertEqual(early["error"]["code"], "lesson_incomplete")

        canary = "PRIVATE CLI LESSON CANARY"
        before = len(self.service().storage.events("private"))
        code, invalid, stdout, stderr = self.invoke(
            "lesson",
            "step",
            "--lesson-id",
            lesson["lesson_id"],
            "--observation",
            json.dumps({"raw_transcript": canary}),
            "--idempotency-key",
            "lesson.cli.guarded.raw",
        )
        self.assertEqual(code, 1)
        self.assertFalse(stdout)
        self.assertTrue(stderr)
        self.assertEqual(invalid["error"]["code"], "invalid_lesson_observation")
        self.assertNotIn(canary, json.dumps(invalid))
        self.assertEqual(len(self.service().storage.events("private")), before)

        for index, stage_id in enumerate(LESSON_STAGE_IDS):
            code, stepped, _, _ = self.invoke(
                "lesson",
                "step",
                "--lesson-id",
                lesson["lesson_id"],
                "--step",
                stage_id,
                "--expected-version",
                str(lesson["version"]),
                "--idempotency-key",
                "lesson.cli.guarded.step.%d" % index,
            )
            self.assertEqual(code, 0)
            lesson = stepped["lesson"]

        before = len(self.service().storage.events("private"))
        code, planned, _, _ = self.invoke(
            "lesson",
            "complete",
            "--lesson-id",
            lesson["lesson_id"],
            "--expected-version",
            str(lesson["version"]),
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertEqual(planned["plan"]["completion_quality"], "completed_with_evidence_gaps")
        self.assertEqual(len(self.service().storage.events("private")), before)

        code, completed, _, _ = self.invoke(
            "lesson",
            "complete",
            "--lesson-id",
            lesson["lesson_id"],
            "--expected-version",
            str(lesson["version"]),
            "--idempotency-key",
            "lesson.cli.guarded.complete",
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            completed["lesson"]["completion_quality"],
            "completed_with_evidence_gaps",
        )
        self.assertFalse(completed["lesson"]["completion_summary"]["mastery_claimed"])


if __name__ == "__main__":
    unittest.main()
