import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hapa_language.cli import main


class WikiDictRefreshPlanTests(unittest.TestCase):
    def test_cli_projects_pinned_inputs_without_state(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "never-open"
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch("hapa_language.cli._service", side_effect=AssertionError("state was opened")):
                self.assertEqual(main(["--state-root", str(state), "wikidict-refresh-plan"],
                                      stdout=stdout, stderr=stderr), 0)
            self.assertFalse(state.exists())
            self.assertFalse(stderr.getvalue())
            data = json.loads(stdout.getvalue())
            self.assertEqual(data["planned_artifacts"], 18)
            self.assertEqual(data["planned_compressed_bytes"], 4333272398)
            self.assertEqual([row["language"] for row in data["by_language"]],
                             ["en", "it", "ja", "zh", "vi", "ko"])
            self.assertTrue(all(row["pinned_files"] == 3 for row in data["by_language"]))
            self.assertEqual(data["acquisition"], "not_observed")
            self.assertEqual(data["activation"], "not_observed")
            self.assertEqual(data["capacity"], "not_checked")
            self.assertEqual(data["missing_relation"], "coverage_unknown")
            self.assertNotIn("/Users/", stdout.getvalue())

    def test_mutated_or_missing_decision_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "adr" / "wikidict-refresh-decision.v1.json"
            path.parent.mkdir()
            for create in (False, True):
                if create:
                    path.write_text("{}")
                with patch("hapa_language.wikidict_refresh_plan.asset_root", return_value=Path(temp)):
                    stdout, stderr = io.StringIO(), io.StringIO()
                    self.assertNotEqual(main(["wikidict-refresh-plan"], stdout=stdout, stderr=stderr), 0)
                    self.assertFalse(stdout.getvalue())
                    error = json.loads(stderr.getvalue())["error"]
                    self.assertEqual(error["code"], "wikidict_refresh_plan_unavailable")
                    self.assertNotIn(temp, stderr.getvalue())
