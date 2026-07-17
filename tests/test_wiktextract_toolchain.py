import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from hapa_language.wiktextract_toolchain import (
    WiktextractToolchainError,
    canonicalize_wiktextract_jsonl,
    runtime_identity_compatible,
    validate_wiktextract_supervision_receipt,
    verify_wiktextract_artifact_inventory,
)


ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN = ROOT / "toolchain" / "wiktextract"
MANIFEST_SHA256 = "40c7ec9be44ecdfc49c01c600ee23e765b8630a153dae7c84ee4a44b8d8d585c"
CANONICAL_SHA256 = {
    "en": "6bcf1df34fcc747023ff8951832f38d77691ee281cf2f053098eca7985defa25",
    "it": "be242e2beceff7ae94029c6e8ac4922c71ed150015f014b21b65d577fdcbec2a",
    "ja": "0c6a3ecbcc406190f5a6764ec967878bcc316df3a1c5eeb8c4c3628cf6be6db8",
    "zh": "0393d3736117e398e55c1e75790eb96296f3832a627b719c45428145728cdabb",
    "vi": "8795fc6cbba90fd33131c955a87edef8c936e938efbe0a9b105f7aaeed21a71b",
    "ko": "075fa92d948cc78faec37f0bb5289ddb4e97f810f521b2723f2b013ff00439ca",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WiktextractToolchainTests(unittest.TestCase):
    def test_closed_inventory_verifies_every_retained_byte(self):
        result = verify_wiktextract_artifact_inventory(
            TOOLCHAIN, expected_manifest_sha256=MANIFEST_SHA256
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["artifact_count"], 174)
        self.assertEqual(result["role_counts"]["wheel"], 31)
        self.assertEqual(result["role_counts"]["license_notice"], 68)
        self.assertFalse(result["network_used"])
        self.assertFalse(result["state_mutated"])

    def _hardlink_copy(self, target: Path) -> None:
        shutil.copytree(TOOLCHAIN, target, copy_function=os.link)

    def test_inventory_rejects_artifact_tamper_extra_missing_and_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            self._hardlink_copy(copy)
            victim = copy / "locks" / "build-requirements.lock"
            victim.unlink()
            victim.write_bytes(b"tampered\n")
            with self.assertRaises(WiktextractToolchainError) as raised:
                verify_wiktextract_artifact_inventory(copy)
            self.assertEqual(raised.exception.code, "wiktextract_inventory_size")

        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            self._hardlink_copy(copy)
            (copy / "extra").write_bytes(b"extra")
            with self.assertRaises(WiktextractToolchainError) as raised:
                verify_wiktextract_artifact_inventory(copy)
            self.assertEqual(raised.exception.code, "wiktextract_inventory_closure")

        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            self._hardlink_copy(copy)
            victim = copy / "locks" / "build-requirements.lock"
            victim.unlink()
            victim.symlink_to(TOOLCHAIN / "locks" / "build-requirements.lock")
            with self.assertRaises(WiktextractToolchainError) as raised:
                verify_wiktextract_artifact_inventory(copy)
            self.assertEqual(
                raised.exception.code, "wiktextract_inventory_artifact_missing"
            )

    def test_six_edition_goldens_preserve_schema_asymmetry(self):
        observed = {}
        for edition, expected in CANONICAL_SHA256.items():
            raw = (TOOLCHAIN / "golden" / "raw" / f"{edition}.jsonl").read_bytes()
            result = canonicalize_wiktextract_jsonl(raw, edition)
            self.assertEqual(result["canonical_sha256"], expected)
            self.assertEqual(result["eligible_record_count"], 1)
            self.assertEqual(result["rejected_record_count"], 0)
            self.assertEqual(
                result["canonical_bytes"],
                (TOOLCHAIN / "golden" / "canonical" / f"{edition}.jsonl").read_bytes(),
            )
            observed[edition] = result["top_level_keysets"]
        self.assertEqual(
            observed["en"], [["lang", "lang_code", "pos", "senses", "word"]]
        )
        self.assertIn("pos_title", observed["it"][0])
        self.assertNotEqual(observed["en"], observed["it"])

    def test_japanese_entry_language_postfilter_is_explicit_and_hashed(self):
        rows = (
            '{"word":"水","lang":"日本語","lang_code":"ja","senses":[]}\n'
            '{"word":"water","lang":"英語","lang_code":"en","senses":[]}\n'
        )
        result = canonicalize_wiktextract_jsonl(rows, "ja")
        self.assertEqual(result["eligible_record_count"], 1)
        self.assertEqual(result["rejected_record_count"], 1)
        self.assertRegex(result["rejected_record_sha256"][0], r"^[0-9a-f]{64}$")
        self.assertIn('"word":"水"', result["canonical_bytes"].decode())
        self.assertNotIn("water", result["canonical_bytes"].decode())

    def test_malformed_scope_and_output_limit_fail_with_stable_codes(self):
        cases = (
            (
                (TOOLCHAIN / "fixtures" / "adversarial" / "malformed-output.jsonl").read_bytes(),
                "en",
                67_108_864,
                "wiktextract_output_json",
            ),
            (b'{"word":"x","lang_code":"en"}\n', "ja", 67_108_864, "wiktextract_output_no_eligible_records"),
            (b'{"word":"x","lang_code":"en"}\n', "xx", 67_108_864, "wiktextract_edition_unsupported"),
            (b'{"word":"x","lang_code":"en"}\n', "en", 1, "wiktextract_output_limit"),
        )
        for raw, edition, maximum, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(WiktextractToolchainError) as raised:
                    canonicalize_wiktextract_jsonl(
                        raw, edition, max_input_bytes=maximum
                    )
                self.assertEqual(raised.exception.code, code)

    def test_runtime_identity_is_exact_and_detects_architecture_drift(self):
        expected = {
            "python_version": "3.12.11",
            "implementation": "CPython",
            "machine": "arm64",
            "platform_tag": "macosx-11.0-arm64",
            "soabi": "cpython-312-darwin",
        }
        self.assertEqual(runtime_identity_compatible(expected, expected), (True, []))
        incompatible = {**expected, "python_version": "3.11.9", "machine": "x86_64"}
        self.assertEqual(
            runtime_identity_compatible(incompatible, expected),
            (False, ["machine", "python_version"]),
        )

    def test_wheel_metadata_submodule_and_license_closure(self):
        wheelhouse = sorted((TOOLCHAIN / "wheelhouse").glob("*.whl"))
        self.assertEqual(len(wheelhouse), 31)
        for wheel in wheelhouse:
            notices = list((TOOLCHAIN / "licenses" / "wheels" / wheel.name).rglob("*"))
            self.assertTrue(any(path.is_file() for path in notices), wheel.name)
        wtp = TOOLCHAIN / "wheelhouse" / "wikitextprocessor-0.4.96-py3-none-any.whl"
        wiktextract = TOOLCHAIN / "wheelhouse" / "wiktextract-1.99.7-py3-none-any.whl"
        with zipfile.ZipFile(wtp) as archive:
            names = archive.namelist()
            scribunto = [name for name in names if "mediawiki-extensions-Scribunto" in name]
            self.assertEqual(len(scribunto), 24)
            self.assertTrue(any(name.endswith("/COPYING") for name in scribunto))
        with zipfile.ZipFile(wiktextract) as archive:
            metadata_name = next(name for name in archive.namelist() if name.endswith("METADATA"))
            metadata = archive.read(metadata_name).decode("utf-8")
            self.assertIn("Requires-Dist: wikitextprocessor==0.4.96", metadata)
            self.assertNotIn("git+", metadata)
            python_sources = b"\n".join(
                archive.read(name)
                for name in archive.namelist()
                if name.endswith(".py")
            )
            self.assertNotIn(b"nltk.download(", python_sources)

    def test_acceptance_receipt_references_exact_retained_evidence(self):
        receipt = json.loads((TOOLCHAIN / "receipts" / "acceptance.json").read_text())
        self.assertFalse(receipt["execution"]["address_space_limit_enforced"])
        self.assertTrue(
            receipt["execution"]["process_tree_rss_supervisor_enforced"]
        )
        self.assertTrue(receipt["execution"]["recursive_descendants_accounted"])
        self.assertEqual(
            receipt["execution"]["process_tree_rss_limit_bytes"], 1_073_741_824
        )
        self.assertIn(
            "production_scale_extraction_and_memory_envelope_not_proven",
            receipt["production_blockers"],
        )
        paths = {
            "install_stdout_sha256": "receipts/offline-install/install.stdout",
            "pip_check_stdout_sha256": "receipts/offline-install/pip-check.stdout",
            "network_negative_stdout_sha256": "receipts/offline-install/network-negative-control.stdout",
            "runtime_identity_stdout_sha256": "receipts/offline-install/runtime-identity.stdout",
            "help_stdout_sha256": "receipts/offline-install/wiktwords-help.stdout",
        }
        for field, relative in paths.items():
            self.assertEqual(receipt["offline_install"][field], sha256(TOOLCHAIN / relative))
        for golden in receipt["goldens"]:
            edition = golden["edition"]
            self.assertEqual(golden["raw_sha256"], sha256(TOOLCHAIN / "golden" / "raw" / f"{edition}.jsonl"))
            self.assertEqual(golden["canonical_sha256"], CANONICAL_SHA256[edition])
        self.assertEqual(
            [row["edition"] for row in receipt["supervised_fixtures"]],
            list(CANONICAL_SHA256),
        )
        for row in receipt["supervised_fixtures"]:
            retained = TOOLCHAIN / row["receipt_path"]
            self.assertEqual(row["receipt_sha256"], sha256(retained))
        self.assertEqual(receipt["adversarial_supervision"]["result"], "5_passed")

    def test_supervision_receipts_are_closed_and_fixture_bounded(self):
        receipt_root = TOOLCHAIN / "receipts" / "supervised-fixtures"
        for edition in CANONICAL_SHA256:
            value = json.loads((receipt_root / f"{edition}.json").read_text())
            result = validate_wiktextract_supervision_receipt(value)
            self.assertTrue(result["ok"])
            self.assertTrue(result["fixture_scope_only"])
            self.assertFalse(result["production_execution_eligible"])
            self.assertEqual(result["edition"], edition)
            self.assertEqual(value["outcome"], "success")
            raw = next(row for row in value["outputs"] if row["role"] == "raw_jsonl")
            self.assertEqual(raw["sha256"], sha256(TOOLCHAIN / "golden" / "raw" / f"{edition}.jsonl"))

    def test_inventory_generator_check_is_pure_and_current(self):
        before = sha256(TOOLCHAIN / "manifest.json")
        subprocess.run(
            [
                os.environ.get("PYTHON", "python3"),
                str(ROOT / "scripts" / "build_wiktextract_toolchain_manifest.py"),
                str(TOOLCHAIN),
                "--sealed-at",
                "2026-07-17T06:13:11Z",
                "--check",
            ],
            check=True,
            cwd=ROOT,
        )
        self.assertEqual(sha256(TOOLCHAIN / "manifest.json"), before)


if __name__ == "__main__":
    unittest.main()
