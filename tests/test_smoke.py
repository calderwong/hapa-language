import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.smoke import run_smoke


ROOT = Path(__file__).resolve().parents[1]


class SmokeTests(unittest.TestCase):
    def test_canonical_smoke_is_complete_and_does_not_use_ambient_state(self):
        with tempfile.TemporaryDirectory() as home:
            ambient = Path(home) / ".hapa-language"
            with mock.patch("pathlib.Path.home", return_value=Path(home)):
                result = run_smoke(data_root=ROOT / "data")
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "passed")
            self.assertTrue(result["isolated_state"])
            self.assertGreaterEqual(len(result["checks"]), 12)
            self.assertFalse(ambient.exists())
            self.assertRegex(result["run_id"], r"^sha256:[0-9a-f]{64}$")
            self.assertGreater(result["duration_seconds"], 0)
            self.assertIsNone(result["error"])
            self.assertEqual(result["tasks"], [])
            self.assertEqual(result["downloads"], [])
            self.assertEqual(len(result["steps_results"]), len(result["checks"]))
            self.assertTrue(
                all(step["duration_seconds"] > 0 for step in result["steps_results"])
            )
            self.assertEqual(
                [step["name"] for step in result["steps_results"]],
                list(result["checks"]),
            )
            self.assertTrue(all(step["error"] is None for step in result["steps_results"]))
            self.assertEqual(
                result["provenance"],
                {
                    "suite": "hapa-language-canonical-smoke",
                    "suite_schema": "hapa.language.smoke.v1",
                    "state_root": "isolated_temporary",
                    "data_root": "committed_repository_data",
                    "evidence_class": "deterministic_fixture_not_pedagogical_or_community_truth",
                },
            )
            rendered = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(str(Path(home)), rendered)
            self.assertNotIn("HAPA_PRIVATE_CANARY", rendered)


if __name__ == "__main__":
    unittest.main()
