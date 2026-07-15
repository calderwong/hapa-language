import copy
import hashlib
import unittest
from pathlib import Path

from hapa_language.events import canonical_json
from hapa_language.smoke import run_smoke


ROOT = Path(__file__).resolve().parents[1]


class VerificationSmokeTests(unittest.TestCase):
    def test_two_isolated_smoke_runs_are_deterministic_and_complete(self):
        first = run_smoke(data_root=ROOT / "data")
        second = run_smoke(data_root=ROOT / "data")

        def normalized(result):
            value = copy.deepcopy(result)
            value.pop("duration_seconds")
            for step in value["steps_results"]:
                step.pop("duration_seconds")
            return value

        self.assertEqual(normalized(first), normalized(second))
        self.assertTrue(first["ok"])
        self.assertEqual(first["status"], "passed")
        self.assertTrue(first["isolated_state"])
        self.assertEqual(len(first["checks"]), 79)
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertGreater(first["duration_seconds"], 0)
        self.assertGreater(second["duration_seconds"], 0)
        self.assertTrue(
            all(step["duration_seconds"] > 0 for step in first["steps_results"])
        )
        self.assertTrue(
            all(step["duration_seconds"] > 0 for step in second["steps_results"])
        )
        failures = {
            name: result
            for name, result in first["checks"].items()
            if result.get("ok") is not True
        }
        self.assertEqual(failures, {})
        run_identity = {
            "ok": first["ok"],
            "status": first["status"],
            "schema_version": first["schema_version"],
            "isolated_state": first["isolated_state"],
            "steps_results": [
                {
                    "name": step["name"],
                    "ok": step["ok"],
                    "error": step["error"],
                    "data": step["data"],
                }
                for step in first["steps_results"]
            ],
            "tasks": first["tasks"],
            "downloads": first["downloads"],
            "provenance": first["provenance"],
        }
        self.assertEqual(
            first["run_id"],
            "sha256:"
            + hashlib.sha256(canonical_json(run_identity).encode("utf-8")).hexdigest(),
        )
        first_digest = hashlib.sha256(
            canonical_json(normalized(first)).encode("utf-8")
        ).hexdigest()
        second_digest = hashlib.sha256(
            canonical_json(normalized(second)).encode("utf-8")
        ).hexdigest()
        self.assertEqual(first_digest, second_digest)


if __name__ == "__main__":
    unittest.main()
