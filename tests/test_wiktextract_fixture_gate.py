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

    def test_receipt_cli_binds_both_artifacts_and_exact_invocation(self):
        import json
        import subprocess
        import sys
        import tempfile

        report = b'{"errors":[]}'
        receipt = {
            "schema": "hapa.wiktextract.fixture-receipt.v1",
            "invocation": "fixture-run-02",
            "output_sha256": PIN,
            "diagnostics_sha256": hashlib.sha256(report).hexdigest(),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, payload in (("entry", ENTRY), ("report", report),
                                  ("receipt", json.dumps(receipt).encode())):
                (root / name).write_bytes(payload)

            def check(invocation):
                return subprocess.run([
                    sys.executable, "-B", str(MODULE_PATH), str(root / "entry"),
                    str(root / "report"), "--word", "water", "--language", "en",
                    "--pos", "noun", "--expected-sha256", PIN,
                    "--receipt", str(root / "receipt"), "--expected-invocation", invocation,
                ], capture_output=True, text=True)

            result = check("fixture-run-02")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["receipt_invocation"], "fixture-run-02")
            result = check("fixture-run-03")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stderr)["code"], "fixture_receipt_invocation_mismatch")
            (root / "report").write_bytes(report + b"\n")
            result = check("fixture-run-02")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stderr)["code"], "fixture_receipt_digest_mismatch")
