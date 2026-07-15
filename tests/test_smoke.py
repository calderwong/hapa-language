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


if __name__ == "__main__":
    unittest.main()
