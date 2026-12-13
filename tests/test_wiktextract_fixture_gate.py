import hashlib
import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "toolchain/wiktextract-source/verify-fixture.py"
SPEC = importlib.util.spec_from_file_location("wiktextract_fixture_gate", MODULE_PATH)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

ENTRY = b'{"word":"water","lang_code":"en","pos":"noun"}\n'
PIN = hashlib.sha256(ENTRY).hexdigest()
EXPECTED = ("water", "en", "noun")


class FixtureGateTest(unittest.TestCase):
    def test_passes_pinned_artifact(self):
        self.assertEqual(gate.verify(ENTRY, b'{"errors":[]}', EXPECTED, PIN)["sha256"], PIN)

    def test_checks_errors_even_when_output_matches(self):
        with self.assertRaisesRegex(gate.Rejected, "^parser_reported_errors$"):
            gate.verify(ENTRY, b'{"errors":[{}]}', EXPECTED, PIN)

    def test_invalid_diagnostics_fail_closed(self):
        for report in (b"", b"{}", b'{"errors":null}', b"[]"):
            with self.subTest(report=report):
                with self.assertRaisesRegex(gate.Rejected, "^invalid_parser_diagnostics$"):
                    gate.verify(ENTRY, report, EXPECTED, PIN)

    def test_rejects_empty_extra_wrong_and_modified_outputs(self):
        for output, code in (
            (b"", "expected_one_fixture_entry"),
            (ENTRY * 2, "expected_one_fixture_entry"),
            (ENTRY.replace(b"water", b"wood"), "unexpected_fixture_identity"),
            (ENTRY.rstrip() + b" \n", "fixture_digest_mismatch"),
        ):
            with self.subTest(code=code):
                with self.assertRaisesRegex(gate.Rejected, f"^{code}$"):
                    gate.verify(output, b'{"errors":[]}', EXPECTED, PIN)
