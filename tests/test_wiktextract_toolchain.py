import ast
import copy
import hashlib
import importlib
import inspect
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import hapa_language.wiktextract_launcher as wiktextract_launcher
import hapa_language.wiktextract_fixture_boundary as wiktextract_fixture_boundary
import hapa_language.wiktextract_supervisor as wiktextract_supervisor
from scripts.build_wiktextract_toolchain_manifest import build as build_manifest
from hapa_language.wiktextract_toolchain import (
    FULL_DUMP_FIXTURE_BINDING,
    OVERRIDE_FIXTURE_BINDINGS,
    PAGE_FIXTURE_BINDINGS,
    WiktextractToolchainError,
    canonicalize_wiktextract_jsonl,
    exact_supervised_golden_outputs,
    expected_sealed_environment,
    runtime_identity_compatible,
    validate_wiktextract_supervision_receipt,
    verify_wiktextract_artifact_inventory,
    verify_wiktextract_execution_inputs,
)
from hapa_language.wiktextract_launcher import (
    WiktextractLaunchError,
    _descriptor_copy,
    _finalize_verified_launch_receipt,
    _require_expected_sealed_environment,
    _sha256_descriptor,
    _validate_and_publish_receipt,
    _verify_private_file,
    _wheel_extract,
    launch_fixture,
    recover_verified_launch_receipt,
)


ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN = ROOT / "toolchain" / "wiktextract"
MANIFEST_SHA256 = "9f1f9860324adae2aaf335e6f505dd4fc5a7b3ce26d2085d8c9f73a00493a2ea"
SEALED_AT = "2026-07-17T17:22:18Z"
WORDS_BYTES = 757_777
WORDS_SHA256 = "54ed02917d6771dcc3e8141218960d020947f7f2ccfd9ac9b320979349746015"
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
    def _materialize_en_bound_outputs(self, output: Path):
        output.mkdir(mode=0o700)
        output.chmod(0o700)
        receipt = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )
        receipt["runtime"]["harness_sha256"] = sha256(
            ROOT / "hapa_language" / "wiktextract_fixture_boundary.py"
        )
        receipt["runtime"]["launcher_sha256"] = sha256(
            ROOT / "hapa_language" / "wiktextract_launcher.py"
        )
        sources = {
            "raw_jsonl": TOOLCHAIN / "golden" / "raw" / "en.jsonl",
            "parser_errors": TOOLCHAIN / "golden" / "errors" / "en.json",
        }
        for row in receipt["outputs"]:
            raw = sources[row["role"]].read_bytes() if row["role"] in sources else b""
            self.assertEqual(len(raw), row["bytes"])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), row["sha256"])
            target = output / row["filename"]
            target.write_bytes(raw)
            target.chmod(0o600)
        return receipt

    def test_closed_inventory_verifies_every_retained_byte(self):
        result = verify_wiktextract_artifact_inventory(
            TOOLCHAIN, expected_manifest_sha256=MANIFEST_SHA256
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["artifact_count"], 184)
        self.assertEqual(result["role_counts"]["wheel"], 31)
        self.assertEqual(result["role_counts"]["license_notice"], 68)
        self.assertFalse(result["network_used"])
        self.assertFalse(result["state_mutated"])

    def test_current_boundary_custody_is_split_from_historical_release_evidence(self):
        release = ROOT / "release"
        custody_path = release / "wiktextract-boundary-manifest.json"
        custody_raw = custody_path.read_bytes()
        custody_sidecar = (
            release / "wiktextract-boundary-manifest.sha256"
        ).read_text(encoding="ascii").split()[0]
        self.assertEqual(hashlib.sha256(custody_raw).hexdigest(), custody_sidecar)
        custody = json.loads(custody_raw)
        self.assertEqual(
            custody["authority_scope"],
            "current_application_package_wiktextract_executable_boundary",
        )
        self.assertEqual(
            custody["historical_release_packet"],
            "manifest.json_is_dated_evidence_only_not_executable_custody",
        )
        rows = {row["path"]: row for row in custody["artifacts"]}
        expected = {
            "hapa_language/wiktextract_launcher.py": ROOT
            / "hapa_language"
            / "wiktextract_launcher.py",
            "hapa_language/wiktextract_fixture_boundary.py": ROOT
            / "hapa_language"
            / "wiktextract_fixture_boundary.py",
            "hapa_language/wiktextract_supervisor.py": ROOT
            / "hapa_language"
            / "wiktextract_supervisor.py",
        }
        self.assertEqual(set(rows), set(expected))
        for relative, path in expected.items():
            self.assertEqual(
                rows[relative],
                {
                    "path": relative,
                    "sha256": sha256(path),
                    "authority": "current_executable_boundary",
                },
            )
        self.assertEqual(
            wiktextract_launcher._verify_launcher_release_custody(),
            {relative: sha256(path) for relative, path in expected.items()},
        )

        historical = json.loads((release / "manifest.json").read_text())
        self.assertEqual(
            historical["authority_scope"],
            "dated_prototype_evidence_index_not_current_executable_custody",
        )
        self.assertEqual(
            historical["current_executable_custody"],
            "release/wiktextract-boundary-manifest.json",
        )
        self.assertFalse(
            any(
                row.get("evidence_class") == "trusted_wiktextract_launcher"
                for row in historical["artifacts"]
            )
        )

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
                raised.exception.code, "wiktextract_inventory_symlink"
            )

    def test_governed_words_artifact_missing_tamper_and_symlink_fail_closed(self):
        relative = Path("nltk-data") / "corpora" / "words.zip"
        cases = ("missing", "tamper", "symlink")
        expected_codes = {
            "missing": "wiktextract_inventory_artifact_missing",
            "tamper": "wiktextract_inventory_artifact_tamper",
            "symlink": "wiktextract_inventory_symlink",
        }
        for mutation in cases:
            with self.subTest(mutation=mutation):
                with tempfile.TemporaryDirectory() as temporary:
                    copy = Path(temporary) / "copy"
                    self._hardlink_copy(copy)
                    victim = copy / relative
                    if mutation == "missing":
                        victim.unlink()
                    elif mutation == "tamper":
                        raw = bytearray(victim.read_bytes())
                        victim.unlink()
                        raw[0] ^= 1
                        victim.write_bytes(raw)
                    else:
                        victim.unlink()
                        victim.symlink_to(TOOLCHAIN / relative)
                    with self.assertRaises(WiktextractToolchainError) as raised:
                        verify_wiktextract_artifact_inventory(copy)
                    self.assertEqual(raised.exception.code, expected_codes[mutation])

    def test_builder_and_verifier_lstat_every_node_without_following(self):
        mutations = ("directory_symlink", "broken_symlink", "fifo")
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                with tempfile.TemporaryDirectory() as temporary:
                    copy = Path(temporary) / "copy"
                    self._hardlink_copy(copy)
                    if mutation == "directory_symlink":
                        (copy / "unsafe-directory").symlink_to(
                            TOOLCHAIN / "fixtures", target_is_directory=True
                        )
                        code = "wiktextract_inventory_symlink"
                    elif mutation == "broken_symlink":
                        (copy / "unsafe-broken").symlink_to(
                            Path(temporary) / "absent", target_is_directory=True
                        )
                        code = "wiktextract_inventory_symlink"
                    else:
                        os.mkfifo(copy / "unsafe-fifo")
                        code = "wiktextract_inventory_node_type"
                    with self.assertRaises(WiktextractToolchainError) as verifier:
                        verify_wiktextract_artifact_inventory(copy)
                    self.assertEqual(verifier.exception.code, code)
                    with self.assertRaises(WiktextractToolchainError) as builder:
                        build_manifest(copy, SEALED_AT)
                    self.assertEqual(builder.exception.code, code)

    def test_unzipped_words_directory_symlink_cannot_outrank_exact_zip(self):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            self._hardlink_copy(copy)
            attacker = Path(temporary) / "attacker-words"
            attacker.mkdir()
            (attacker / "en").write_text("attacker\n", encoding="utf-8")
            (copy / "nltk-data" / "corpora" / "words").symlink_to(
                attacker, target_is_directory=True
            )
            with self.assertRaises(WiktextractToolchainError) as raised:
                verify_wiktextract_artifact_inventory(
                    copy, expected_manifest_sha256=MANIFEST_SHA256
                )
            self.assertEqual(raised.exception.code, "wiktextract_inventory_symlink")

    def test_execution_binding_closes_every_authorized_path_role_and_digest(self):
        manifest = json.loads((TOOLCHAIN / "manifest.json").read_text())
        entries = {row["path"]: row for row in manifest["entries"]}
        self.assertEqual(set(PAGE_FIXTURE_BINDINGS), set(CANONICAL_SHA256))
        for edition, binding in PAGE_FIXTURE_BINDINGS.items():
            with self.subTest(edition=edition):
                self.assertEqual(
                    {key: entries[binding["path"]][key] for key in ("role", "bytes", "sha256")},
                    {key: binding[key] for key in ("role", "bytes", "sha256")},
                )
        self.assertEqual(set(OVERRIDE_FIXTURE_BINDINGS), {"it"})
        self.assertEqual(FULL_DUMP_FIXTURE_BINDING["edition"], "en")

        exact = verify_wiktextract_execution_inputs(
            TOOLCHAIN,
            expected_manifest_sha256=MANIFEST_SHA256,
            edition="it",
            fixture=TOOLCHAIN / PAGE_FIXTURE_BINDINGS["it"]["path"],
            override=TOOLCHAIN / OVERRIDE_FIXTURE_BINDINGS["it"]["path"],
            nltk_data=TOOLCHAIN / "nltk-data",
        )
        self.assertTrue(exact["ok"])
        self.assertEqual(exact["fixture"]["role"], "derived_parser_fixture")
        self.assertEqual(exact["override"]["role"], "derived_parser_fixture")
        full_dump = verify_wiktextract_execution_inputs(
            TOOLCHAIN,
            expected_manifest_sha256=MANIFEST_SHA256,
            edition="en",
            fixture=TOOLCHAIN / FULL_DUMP_FIXTURE_BINDING["path"],
            full_dump=True,
            nltk_data=TOOLCHAIN / "nltk-data",
        )
        self.assertEqual(full_dump["fixture"]["role"], "adversarial_fixture")

    def test_execution_rejects_modified_wrong_and_same_basename_fixtures(self):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            self._hardlink_copy(copy)
            fixture = copy / PAGE_FIXTURE_BINDINGS["en"]["path"]
            fixture.unlink()
            fixture.write_bytes(b"modified retained fixture\n")
            with self.assertRaises(WiktextractToolchainError) as modified:
                verify_wiktextract_execution_inputs(
                    copy,
                    expected_manifest_sha256=MANIFEST_SHA256,
                    edition="en",
                    fixture=fixture,
                    nltk_data=copy / "nltk-data",
                )
            self.assertIn(
                modified.exception.code,
                {"wiktextract_inventory_size", "wiktextract_inventory_artifact_tamper"},
            )

        with self.assertRaises(WiktextractToolchainError) as wrong:
            verify_wiktextract_execution_inputs(
                TOOLCHAIN,
                expected_manifest_sha256=MANIFEST_SHA256,
                edition="en",
                fixture=TOOLCHAIN / PAGE_FIXTURE_BINDINGS["it"]["path"],
                nltk_data=TOOLCHAIN / "nltk-data",
            )
        self.assertEqual(wrong.exception.code, "wiktextract_fixture_binding")

        with tempfile.TemporaryDirectory() as temporary:
            same_basename = Path(temporary) / Path(
                PAGE_FIXTURE_BINDINGS["en"]["path"]
            ).name
            shutil.copyfile(
                TOOLCHAIN / PAGE_FIXTURE_BINDINGS["en"]["path"], same_basename
            )
            with self.assertRaises(WiktextractToolchainError) as copied:
                verify_wiktextract_execution_inputs(
                    TOOLCHAIN,
                    expected_manifest_sha256=MANIFEST_SHA256,
                    edition="en",
                    fixture=same_basename,
                    nltk_data=TOOLCHAIN / "nltk-data",
                )
            self.assertEqual(copied.exception.code, "wiktextract_fixture_binding")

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
            dumpparser = archive.read("wikitextprocessor/dumpparser.py")
            interwiki = archive.read("wikitextprocessor/interwiki.py")
            wikidata = archive.read("wikitextprocessor/wikidata.py")
            self.assertLess(
                dumpparser.index(b"if offline_mode():"),
                dumpparser.index(b'shutil.which("lbzcat")'),
            )
            self.assertIn(b'return bz2.open(dump_path, "rb")', dumpparser)
            self.assertIn(b"hapa_offline_interwiki_unavailable", interwiki)
            self.assertIn(b"OfflineDependencyError", wikidata)
            request_import_sources = {
                name
                for name in archive.namelist()
                if name.endswith(".py")
                and (
                    b"import requests" in archive.read(name)
                    or b"from requests import" in archive.read(name)
                    or b"from requests.adapters import" in archive.read(name)
                )
            }
            self.assertEqual(
                request_import_sources,
                {
                    "wikitextprocessor/core.py",
                    "wikitextprocessor/interwiki.py",
                    "wikitextprocessor/wikidata.py",
                },
            )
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
            english_words = archive.read(
                "wiktextract/extractor/en/english_words.py"
            )
            self.assertIn(b"from nltk.corpus import words", english_words)
            self.assertIn(b'words.words("en")', english_words)
            self.assertNotIn(b"brown.words", english_words.lower())
            self.assertIn(
                b"if num_processes == 1:",
                archive.read("wiktextract/thesaurus.py"),
            )
            self.assertIn(
                b"if num_processes == 1:",
                archive.read("wiktextract/wiktionary.py"),
            )
            self.assertNotIn(b"import requests", python_sources)
            self.assertNotIn(b"from requests import", python_sources)
            wiktwords = archive.read("wiktextract/wiktwords.py")
            config = archive.read("wiktextract/config.py")
            shared = archive.read("wiktextract/extractor/share.py")
            self.assertIn(b"with open(args.redirects_file) as f:", wiktwords)
            self.assertIn(b"self.redirects: SoundFileRedirects = {}", config)
            self.assertIn(
                b"https://commons.wikimedia.org/wiki/Special:FilePath/", shared
            )

    def test_public_domain_words_custody_and_old_brown_paths_are_absent(self):
        artifact = TOOLCHAIN / "nltk-data" / "corpora" / "words.zip"
        self.assertEqual(artifact.stat().st_size, WORDS_BYTES)
        self.assertEqual(sha256(artifact), WORDS_SHA256)
        with zipfile.ZipFile(artifact) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {"words/", "words/en", "words/en-basic", "words/README"},
            )
            self.assertGreater(len(archive.read("words/en")), 2_000_000)
        receipt = json.loads(
            (TOOLCHAIN / "receipts" / "nltk-words.json").read_text()
        )
        self.assertEqual(receipt["package"]["bytes"], WORDS_BYTES)
        self.assertEqual(receipt["package"]["local_sha256"], WORDS_SHA256)
        self.assertEqual(receipt["package"]["selected_fileid"], "en")
        self.assertEqual(receipt["rights"]["effective_policy"], "public_domain")
        self.assertFalse(
            receipt["rights"]["blocks_commercial_or_unrestricted_production_release"]
        )
        for retired in (
            TOOLCHAIN / "nltk-data" / "corpora" / "brown.zip",
            TOOLCHAIN / "receipts" / "nltk-brown.json",
            TOOLCHAIN / "licenses" / "sources" / "nltk-brown-README.txt",
        ):
            self.assertFalse(retired.exists())

    def test_acceptance_receipt_references_exact_retained_evidence(self):
        receipt = json.loads((TOOLCHAIN / "receipts" / "acceptance.json").read_text())
        self.assertEqual(
            receipt["schema_version"],
            "hapa.language.wiktextract-acceptance-receipt.v6",
        )
        self.assertTrue(receipt["execution"]["checkout_inventory_verified_pre_and_post"])
        self.assertTrue(receipt["execution"]["no_follow_descendant_scan"])
        self.assertTrue(
            receipt["execution"]["exact_fixture_path_role_length_sha256_bindings"]
        )
        self.assertFalse(receipt["execution"]["address_space_limit_enforced"])
        self.assertTrue(
            receipt["execution"]["process_tree_rss_supervisor_enforced"]
        )
        self.assertTrue(receipt["execution"]["recursive_descendants_accounted"])
        self.assertTrue(receipt["execution"]["fresh_isolated_package_child_process"])
        self.assertTrue(
            receipt["execution"][
                "parent_process_function_replacement_cannot_supply_receipt"
            ]
        )
        self.assertTrue(
            receipt["execution"][
                "application_executor_callback_absent_from_success_path"
            ]
        )
        self.assertTrue(
            receipt["execution"][
                "trusted_launcher_process_interpreter_stdlib_and_os_boundary_assumed_intact"
            ]
        )
        self.assertFalse(
            receipt["execution"][
                "arbitrary_code_execution_inside_trusted_launcher_process_resisted"
            ]
        )
        self.assertTrue(
            receipt["execution"]["closed_output_directory_before_receipt_publication"]
        )
        self.assertTrue(
            receipt["execution"][
                "claimed_output_no_follow_descriptor_hash_and_path_identity"
            ]
        )
        self.assertTrue(
            receipt["execution"]["claimed_output_single_link_regular_mode_0600"]
        )
        self.assertTrue(
            receipt["execution"]["claimed_output_exact_role_filename_bytes_sha256"]
        )
        self.assertTrue(
            receipt["execution"][
                "claimed_outputs_rechecked_across_receipt_publication"
            ]
        )
        for guarantee in (
            "launcher_current_boundary_custody_manifest_bound",
            "publication_transaction_withheld_until_stage_cleanup",
            "complete_receipt_validated_before_intent_receipt_commit_publication",
            "receipt_control_files_direct_final_name_no_clobber",
            "receipt_control_files_device_inode_mode_link_count_length_sha256_verified",
            "receipt_control_file_and_directory_fsync_each_transition",
            "commit_binds_directory_intent_receipt_and_outputs",
            "committed_publication_reverified_before_success",
            "committed_publication_recovery_reverifies_after_directory_fsync",
            "publication_failure_preserves_transaction_for_recovery",
            "receipt_protocol_has_no_unlink_rename_or_replace",
        ):
            self.assertTrue(receipt["execution"][guarantee])
        self.assertFalse(
            receipt["execution"]["historical_release_packet_executable_authority"]
        )
        self.assertEqual(
            receipt["execution"]["process_tree_rss_limit_bytes"], 1_073_741_824
        )
        self.assertIn(
            "production_scale_extraction_and_memory_envelope_not_proven",
            receipt["production_blockers"],
        )
        self.assertIn(
            "locked_commons_sound_redirect_map_not_acquired",
            receipt["production_blockers"],
        )
        self.assertEqual(
            receipt["execution"]["offline_commons_redirect_behavior"],
            "fixture_not_applicable_no_audio_records_production_requires_local_redirect_map",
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
        self.assertEqual(receipt["adversarial_supervision"]["result"], "6_passed")
        stress = receipt["adversarial_supervision"]
        stress_path = TOOLCHAIN / stress["immediate_exit_stress_receipt_path"]
        self.assertEqual(
            stress["immediate_exit_stress_receipt_sha256"], sha256(stress_path)
        )
        self.assertEqual(stress["immediate_exit_stress_iterations"], 100)
        full_dump = receipt["full_dump_fixture"]
        self.assertEqual(
            full_dump["receipt_sha256"], sha256(TOOLCHAIN / full_dump["receipt_path"])
        )
        vocabulary = receipt["english_vocabulary"]
        self.assertEqual(
            vocabulary["probe_receipt_sha256"],
            sha256(TOOLCHAIN / vocabulary["probe_receipt_path"]),
        )

    def test_tiny_full_dump_is_single_process_and_matches_retained_goldens(self):
        receipt = json.loads(
            (
                TOOLCHAIN
                / "receipts"
                / "supervised-fixtures"
                / "full-dump-en.json"
            ).read_text()
        )
        result = validate_wiktextract_supervision_receipt(receipt)
        self.assertTrue(result["ok"])
        self.assertTrue(result["fixture_scope_only"])
        self.assertFalse(result["production_execution_eligible"])
        self.assertEqual(receipt["outcome"], "success")
        self.assertEqual(receipt["observed"]["peak_process_count"], 1)
        roles = {row["role"]: row for row in receipt["outputs"]}
        expected = {
            "raw_jsonl": "en.jsonl",
            "parser_errors": "en-errors.json",
            "supervisor_stdout": "en-stdout.txt",
        }
        for role, filename in expected.items():
            self.assertEqual(
                roles[role]["sha256"],
                sha256(TOOLCHAIN / "golden" / "full-dump" / filename),
            )
        stdout = (TOOLCHAIN / "golden" / "full-dump" / "en-stdout.txt").read_text()
        self.assertIn("Offline interwiki map is unavailable", stdout)

    def test_english_vocabulary_differential_is_exact_and_reviewed(self):
        differential_path = (
            TOOLCHAIN
            / "fixtures"
            / "adversarial"
            / "english-vocabulary-probes.json"
        )
        differential = json.loads(differential_path.read_text())
        probe = json.loads(
            (TOOLCHAIN / "receipts" / "english-vocabulary-current.json").read_text()
        )
        candidate = differential["candidate"]
        self.assertEqual(candidate["runtime_data"], "nltk-data/corpora/words.zip#en")
        self.assertEqual(probe["runtime_data"], candidate["runtime_data"])
        self.assertEqual(probe["english_words_count"], 377_223)
        self.assertEqual(probe["english_words_count"], candidate["english_words_count"])
        self.assertEqual(
            probe["english_words_sha256"], candidate["english_words_sha256"]
        )
        self.assertEqual(probe["probe_sha256"], sha256(differential_path))
        expected_classifications = {
            row["text"]: row["candidate"] for row in differential["cases"]
        }
        self.assertEqual(probe["classifications"], expected_classifications)
        intents = {row["intent"] for row in differential["cases"]}
        self.assertIn("rights_compatible_gain", intents)
        self.assertIn("reviewed_baseline_delta", intents)

    def test_commons_redirect_map_is_explicitly_fixture_inapplicable(self):
        forbidden_fields = ('"audio"', '"ogg_url"', '"mp3_url"')
        paths = sorted((TOOLCHAIN / "golden" / "raw").glob("*.jsonl"))
        paths.append(TOOLCHAIN / "golden" / "full-dump" / "en.jsonl")
        for path in paths:
            with self.subTest(path=path.name):
                raw = path.read_text()
                for field in forbidden_fields:
                    self.assertNotIn(field, raw)

    def test_immediate_exit_stress_receipt_closes_one_hundred_successes(self):
        path = TOOLCHAIN / "receipts" / "supervisor-immediate-exit-stress.json"
        receipt = json.loads(path.read_text())
        self.assertEqual(receipt["outcome"], "verified")
        self.assertEqual(receipt["iterations"], 100)
        self.assertEqual(receipt["successful_iterations"], 100)
        self.assertEqual(receipt["failure_codes"], [])
        self.assertTrue(receipt["bounded_exit_wait_enabled"])
        self.assertEqual(receipt["termination_triggered_iterations"], 0)
        self.assertFalse(receipt["network_used"])
        self.assertFalse(receipt["state_mutated"])
        self.assertEqual(
            receipt["supervisor_source_sha256"],
            "08457641a6cd4c99c2ef78c53eb22a7c7d3f0f1fd15f963e09300694de324804",
        )

    def test_supervision_receipts_are_closed_and_fixture_bounded(self):
        receipt_root = TOOLCHAIN / "receipts" / "supervised-fixtures"
        harness_sha256 = sha256(
            ROOT / "hapa_language" / "wiktextract_fixture_boundary.py"
        )
        for edition in CANONICAL_SHA256:
            value = json.loads((receipt_root / f"{edition}.json").read_text())
            result = validate_wiktextract_supervision_receipt(value)
            self.assertTrue(result["ok"])
            self.assertTrue(result["fixture_scope_only"])
            self.assertFalse(result["production_execution_eligible"])
            self.assertEqual(result["edition"], edition)
            self.assertEqual(value["outcome"], "success")
            self.assertEqual(value["runtime"]["harness_sha256"], harness_sha256)
            self.assertEqual(
                value["runtime"]["inventory_verification"],
                "external_manifest_verified_then_descriptor_staged_and_postchecked",
            )
            self.assertTrue(value["runtime"]["no_follow_descendant_scan"])
            self.assertTrue(value["runtime"]["descriptor_staging"])
            self.assertEqual(
                value["fixture"]["path"], PAGE_FIXTURE_BINDINGS[edition]["path"]
            )
            self.assertEqual(value["fixture"]["role"], "derived_parser_fixture")
            if edition == "it":
                self.assertEqual(
                    value["override"]["path"],
                    OVERRIDE_FIXTURE_BINDINGS["it"]["path"],
                )
            else:
                self.assertIsNone(value["override"])
            raw = next(row for row in value["outputs"] if row["role"] == "raw_jsonl")
            self.assertEqual(raw["sha256"], sha256(TOOLCHAIN / "golden" / "raw" / f"{edition}.jsonl"))

    def test_supervision_receipt_rejects_wrong_fixture_path_and_override_role(self):
        retained = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )
        wrong_path = json.loads(json.dumps(retained))
        wrong_path["fixture"]["path"] = "fixtures/adversarial/en-water.wikitext"
        with self.assertRaises(WiktextractToolchainError) as path_error:
            validate_wiktextract_supervision_receipt(wrong_path)
        self.assertEqual(path_error.exception.code, "wiktextract_supervision_fixture")

        wrong_override = json.loads(json.dumps(retained))
        wrong_override["override"] = {
            **OVERRIDE_FIXTURE_BINDINGS["it"],
            "filename": "it-overrides.json",
        }
        with self.assertRaises(WiktextractToolchainError) as override_error:
            validate_wiktextract_supervision_receipt(wrong_override)
        self.assertEqual(
            override_error.exception.code, "wiktextract_supervision_override"
        )

    def test_receipt_rejects_shaped_hash_arbitrary_limits_environment_and_output(self):
        retained = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )
        mutations = (
            ("runtime_hash", "wiktextract_supervision_runtime"),
            ("command_hash", "wiktextract_supervision_runtime"),
            ("limit", "wiktextract_supervision_limits"),
            ("environment", "wiktextract_supervision_runtime"),
            ("output", "wiktextract_supervision_success"),
        )
        for mutation, code in mutations:
            with self.subTest(mutation=mutation):
                value = copy.deepcopy(retained)
                if mutation == "runtime_hash":
                    value["runtime"]["python_sha256"] = "z" * 64
                elif mutation == "command_hash":
                    value["runtime"]["command_contract_sha256"] = "z" * 64
                elif mutation == "limit":
                    value["limits"]["wall_deadline_seconds"] = 301
                elif mutation == "environment":
                    value["runtime"]["sealed_environment"]["staged_file_count"] += 1
                else:
                    value["outputs"][0]["sha256"] = "z" * 64
                with self.assertRaises(WiktextractToolchainError) as raised:
                    validate_wiktextract_supervision_receipt(value)
                self.assertEqual(raised.exception.code, code)

    def test_retained_harness_import_reload_and_global_reset_never_runs_supervisor(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            name = "_hapa_retained_harness_capability_regression"
            harness = root / (name + ".py")
            shutil.copyfile(TOOLCHAIN / "harness" / "run_fixture.py", harness)
            marker = root / "supervisor-imported"
            (root / "supervisor.py").write_text(
                "from pathlib import Path\nPath(%r).write_text('unsafe')\n"
                % str(marker),
                encoding="utf-8",
            )
            sys.path.insert(0, str(root))
            try:
                module = importlib.import_module(name)
                module.__dict__["_HAPA_TRUSTED_LAUNCH_CAPABILITY"] = object()
                with self.assertRaises(PermissionError):
                    module.run_verified_launch({}, object())
                reloaded = importlib.reload(module)
                reloaded.__dict__["_HAPA_TRUSTED_LAUNCH_CAPABILITY"] = object()
                with self.assertRaises(PermissionError):
                    reloaded.run_verified_launch({}, object())
            finally:
                sys.modules.pop(name, None)
                sys.path.remove(str(root))
            self.assertFalse(marker.exists())

            completed = subprocess.run(
                [sys.executable, str(harness)],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("direct harness execution is prohibited", completed.stderr)
            self.assertFalse(marker.exists())

    def test_retained_supervisor_import_reload_and_global_reset_always_refuses(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            name = "_hapa_retained_supervisor_capability_regression"
            retained = Path(temporary) / (name + ".py")
            shutil.copyfile(TOOLCHAIN / "harness" / "supervisor.py", retained)
            sys.path.insert(0, temporary)
            try:
                module = importlib.import_module(name)
                for action in ("import", "reload", "global_reset"):
                    with self.subTest(action=action):
                        if action == "reload":
                            module = importlib.reload(module)
                        elif action == "global_reset":
                            module.__dict__["_HAPA_TRUSTED_LAUNCH_CAPABILITY"] = object()
                        with self.assertRaises(PermissionError):
                            module.supervise([])
            finally:
                sys.modules.pop(name, None)
                sys.path.remove(temporary)

    def test_direct_harness_refuses_before_adjacent_supervisor_import(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            harness = root / "run_fixture.py"
            shutil.copyfile(TOOLCHAIN / "harness" / "run_fixture.py", harness)
            marker = root / "supervisor-imported"
            (root / "supervisor.py").write_text(
                "from pathlib import Path\nPath(%r).write_text('unsafe')\n"
                % str(marker),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [sys.executable, str(harness)],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("direct harness execution is prohibited", completed.stderr)
            self.assertFalse(marker.exists())

    def test_postflight_hashes_open_descriptor_and_rejects_concurrent_path_replacement(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            source = root / "source"
            staged = root / "staged"
            source.write_bytes(b"descriptor source\n")
            expected = {
                "bytes": source.stat().st_size,
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            }
            record = _descriptor_copy(source, staged, expected)
            replacement = root / "replacement"
            replacement.write_bytes(staged.read_bytes())
            replacement.chmod(0o600)
            original_hash = _sha256_descriptor

            def replace_after_open(descriptor):
                os.replace(replacement, staged)
                return original_hash(descriptor)

            with mock.patch(
                "hapa_language.wiktextract_launcher._sha256_descriptor",
                side_effect=replace_after_open,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _verify_private_file(record)
            self.assertEqual(
                raised.exception.code, "wiktextract_staged_postflight_failed"
            )

    def test_expected_environment_pre_and_post_mismatch_fail_closed(self):
        receipt = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )
        for phase in ("pre_environment", "post_environment"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory(
                dir=ROOT
            ) as temporary:
                output = Path(temporary) / "output"
                output.mkdir(mode=0o700)
                environments = {
                    "pre_environment": copy.deepcopy(expected_sealed_environment()),
                    "post_environment": copy.deepcopy(expected_sealed_environment()),
                }
                environments[phase]["staged_file_count"] += 1
                receipt_path = output / "receipt.json"
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        receipt_path,
                        receipt,
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                        **environments,
                    )
                self.assertEqual(
                    raised.exception.code, "sealed_runtime_environment_not_proven"
                )
                self.assertFalse(receipt_path.exists())

    def test_invalid_complete_receipt_is_never_atomically_published(self):
        retained = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )
        retained["runtime"]["sealed_environment"]["staged_file_count"] += 1
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            output.mkdir(mode=0o700)
            receipt_path = output / "receipt.json"
            with self.assertRaises(WiktextractLaunchError) as raised:
                _validate_and_publish_receipt(
                    receipt_path,
                    retained,
                    output_root=output,
                    expected_outputs=exact_supervised_golden_outputs("en"),
                )
            self.assertEqual(
                raised.exception.code, "wiktextract_supervision_receipt_invalid"
            )
            self.assertFalse(receipt_path.exists())

    def test_bound_output_publication_rejects_missing_extra_renamed_symlink_hardlink_and_mode(self):
        for mutation in (
            "missing",
            "extra",
            "renamed",
            "symlink",
            "hardlink",
            "mode",
        ):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory(
                dir=ROOT
            ) as temporary:
                root = Path(temporary)
                output = root / "output"
                receipt = self._materialize_en_bound_outputs(output)
                raw = output / "en.jsonl"
                if mutation == "missing":
                    raw.unlink()
                elif mutation == "extra":
                    extra = output / "extra"
                    extra.write_bytes(b"extra")
                    extra.chmod(0o600)
                elif mutation == "renamed":
                    raw.rename(output / "renamed.jsonl")
                elif mutation == "symlink":
                    target = root / "symlink-target"
                    target.write_bytes(raw.read_bytes())
                    target.chmod(0o600)
                    raw.unlink()
                    raw.symlink_to(target)
                elif mutation == "hardlink":
                    os.link(raw, root / "second-link")
                else:
                    raw.chmod(0o644)
                receipt_path = output / "receipt.json"
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        receipt_path,
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
                self.assertEqual(
                    raised.exception.code, "wiktextract_output_binding_failed"
                )
                self.assertFalse(receipt_path.exists())

    def test_bound_output_publication_rejects_concurrent_replacement_and_torn_write(self):
        for mutation in ("replaced", "torn"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory(
                dir=ROOT
            ) as temporary:
                root = Path(temporary)
                output = root / "output"
                receipt = self._materialize_en_bound_outputs(output)
                raw = output / "en.jsonl"
                original_hash = wiktextract_launcher._sha256_descriptor
                mutation_applied = False

                def mutate_during_hash(descriptor):
                    nonlocal mutation_applied
                    if not mutation_applied:
                        mutation_applied = True
                        if mutation == "replaced":
                            replacement = root / "replacement"
                            replacement.write_bytes(raw.read_bytes())
                            replacement.chmod(0o600)
                            os.replace(replacement, raw)
                        else:
                            with raw.open("r+b", buffering=0) as handle:
                                handle.seek(0)
                                handle.write(b"X")
                                os.fsync(handle.fileno())
                    return original_hash(descriptor)

                receipt_path = output / "receipt.json"
                with mock.patch(
                    "hapa_language.wiktextract_launcher._sha256_descriptor",
                    side_effect=mutate_during_hash,
                ):
                    with self.assertRaises(WiktextractLaunchError) as raised:
                        _finalize_verified_launch_receipt(
                            receipt_path,
                            receipt,
                            pre_environment=expected_sealed_environment(),
                            post_environment=expected_sealed_environment(),
                            output_root=output,
                            expected_outputs=exact_supervised_golden_outputs("en"),
                        )
                self.assertTrue(mutation_applied)
                self.assertEqual(
                    raised.exception.code, "wiktextract_output_binding_failed"
                )
                self.assertFalse(receipt_path.exists())

    def test_receipt_publication_is_no_clobber_at_the_exact_final_name_transition(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            receipt = self._materialize_en_bound_outputs(output)
            receipt_path = output / "receipt.json"
            occupant = b"racing caller-owned occupant\n"
            original_open = os.open
            occupied = False

            def occupy_target_then_open(path, flags, mode=0o777, *, dir_fd=None):
                nonlocal occupied
                if (
                    path == wiktextract_launcher.RECEIPT_NAME
                    and flags & os.O_CREAT
                    and not occupied
                ):
                    occupied = True
                    descriptor = original_open(
                        path,
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=dir_fd,
                    )
                    try:
                        os.write(descriptor, occupant)
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                return original_open(path, flags, mode, dir_fd=dir_fd)

            with mock.patch(
                "hapa_language.wiktextract_launcher.os.open",
                side_effect=occupy_target_then_open,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        receipt_path,
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(occupied)
            self.assertEqual(
                raised.exception.code,
                "wiktextract_receipt_publication_indeterminate",
            )
            self.assertEqual(receipt_path.read_bytes(), occupant)
            self.assertTrue((output / "receipt.intent.json").is_file())
            self.assertFalse((output / "receipt.commit.json").exists())

    def test_intent_directory_fsync_failure_is_preserved_and_non_actionable(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            receipt = self._materialize_en_bound_outputs(output)
            receipt_path = output / "receipt.json"
            original_fsync = os.fsync
            injected = False

            def fail_first_intent_directory_fsync(descriptor):
                nonlocal injected
                observed = os.fstat(descriptor)
                if (
                    stat.S_ISDIR(observed.st_mode)
                    and not injected
                    and "receipt.intent.json" in os.listdir(descriptor)
                ):
                    injected = True
                    raise OSError("injected intent directory fsync failure")
                return original_fsync(descriptor)

            with mock.patch(
                "hapa_language.wiktextract_launcher.os.fsync",
                side_effect=fail_first_intent_directory_fsync,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        receipt_path,
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(injected)
            self.assertEqual(
                raised.exception.code,
                "wiktextract_receipt_publication_indeterminate",
            )
            self.assertFalse(receipt_path.exists())
            self.assertTrue((output / "receipt.intent.json").is_file())
            self.assertFalse((output / "receipt.commit.json").exists())
            with self.assertRaises(WiktextractLaunchError) as recovery:
                recover_verified_launch_receipt(
                    output,
                    receipt=receipt,
                    expected_outputs=exact_supervised_golden_outputs("en"),
                )
            self.assertEqual(recovery.exception.code, "wiktextract_receipt_not_committed")

    def test_persistent_publication_fsync_failure_is_typed_and_never_removes(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            receipt = self._materialize_en_bound_outputs(output)
            receipt_path = output / "receipt.json"
            original_fsync = os.fsync
            directory_failures = 0

            def fail_every_directory_fsync(descriptor):
                nonlocal directory_failures
                if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    directory_failures += 1
                    raise OSError("injected persistent directory fsync failure")
                return original_fsync(descriptor)

            with mock.patch(
                "hapa_language.wiktextract_launcher.os.fsync",
                side_effect=fail_every_directory_fsync,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        receipt_path,
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertGreaterEqual(directory_failures, 1)
            self.assertEqual(
                raised.exception.code,
                "wiktextract_receipt_publication_indeterminate",
            )
            self.assertFalse(receipt_path.exists())
            self.assertTrue((output / "receipt.intent.json").exists())
            self.assertFalse((output / "receipt.commit.json").exists())

    def test_intent_replacement_before_failed_fsync_is_preserved_and_typed(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            output = root / "output"
            receipt = self._materialize_en_bound_outputs(output)
            intent_path = output / "receipt.intent.json"
            replacement = root / "replacement"
            replacement_bytes = b"concurrent replacement must be preserved\n"
            replacement.write_bytes(replacement_bytes)
            replacement.chmod(0o600)
            original_fsync = os.fsync
            injected = False

            def replace_then_fail_directory_fsync(descriptor):
                nonlocal injected
                observed = os.fstat(descriptor)
                if (
                    stat.S_ISDIR(observed.st_mode)
                    and not injected
                    and "receipt.intent.json" in os.listdir(descriptor)
                ):
                    injected = True
                    os.replace(replacement, intent_path)
                    raise OSError("injected postpublication replacement")
                return original_fsync(descriptor)

            with mock.patch(
                "hapa_language.wiktextract_launcher.os.fsync",
                side_effect=replace_then_fail_directory_fsync,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        output / "receipt.json",
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(injected)
            self.assertEqual(
                raised.exception.code,
                "wiktextract_receipt_publication_indeterminate",
            )
            self.assertEqual(intent_path.read_bytes(), replacement_bytes)
            self.assertFalse((output / "receipt.json").exists())
            self.assertFalse((output / "receipt.commit.json").exists())

    def test_commit_directory_fsync_failure_is_recoverable_but_not_returned_success(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            receipt = self._materialize_en_bound_outputs(output)
            original_fsync = os.fsync
            injected = False

            def fail_commit_directory_fsync(descriptor):
                nonlocal injected
                if (
                    stat.S_ISDIR(os.fstat(descriptor).st_mode)
                    and not injected
                    and "receipt.commit.json" in os.listdir(descriptor)
                ):
                    injected = True
                    raise OSError("injected commit directory fsync failure")
                return original_fsync(descriptor)

            with mock.patch(
                "hapa_language.wiktextract_launcher.os.fsync",
                side_effect=fail_commit_directory_fsync,
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        output / "receipt.json",
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(injected)
            self.assertEqual(
                raised.exception.code,
                "wiktextract_receipt_publication_indeterminate",
            )
            recovered = recover_verified_launch_receipt(
                output,
                receipt=receipt,
                expected_outputs=exact_supervised_golden_outputs("en"),
            )
            self.assertEqual(recovered["state"], "committed")

    def test_final_reverification_replacement_is_preserved_without_cleanup(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            output = root / "output"
            receipt = self._materialize_en_bound_outputs(output)
            replacement = root / "unrelated"
            replacement_bytes = b"last-transition replacement survives\n"
            replacement.write_bytes(replacement_bytes)
            replacement.chmod(0o600)
            original_verify = wiktextract_launcher._verify_committed_publication_at
            injected = False

            def replace_before_final_verify(*args, **kwargs):
                nonlocal injected
                if not injected:
                    injected = True
                    os.replace(replacement, output / "receipt.json")
                return original_verify(*args, **kwargs)

            with (
                mock.patch.object(
                    wiktextract_launcher,
                    "_verify_committed_publication_at",
                    side_effect=replace_before_final_verify,
                ),
                mock.patch.object(
                    wiktextract_launcher.os,
                    "unlink",
                    side_effect=AssertionError("publication must never unlink"),
                ),
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        output / "receipt.json",
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(injected)
            self.assertEqual(raised.exception.code, "wiktextract_receipt_not_committed")
            self.assertEqual((output / "receipt.json").read_bytes(), replacement_bytes)
            self.assertTrue((output / "receipt.intent.json").exists())
            self.assertTrue((output / "receipt.commit.json").exists())

    def test_outer_error_preserves_all_transaction_and_unrelated_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary) / "output"
            receipt = self._materialize_en_bound_outputs(output)
            original_verify = wiktextract_launcher._verify_committed_publication_at
            injected = False

            def add_unrelated_before_outer_verify(directory_descriptor, **kwargs):
                nonlocal injected
                if not injected:
                    injected = True
                    descriptor = os.open(
                        "unrelated.marker",
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=directory_descriptor,
                    )
                    try:
                        os.write(descriptor, b"preserve me\n")
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                return original_verify(directory_descriptor, **kwargs)

            with (
                mock.patch.object(
                    wiktextract_launcher,
                    "_verify_committed_publication_at",
                    side_effect=add_unrelated_before_outer_verify,
                ),
                mock.patch.object(
                    wiktextract_launcher.os,
                    "unlink",
                    side_effect=AssertionError("publication must never unlink"),
                ),
            ):
                with self.assertRaises(WiktextractLaunchError) as raised:
                    _finalize_verified_launch_receipt(
                        output / "receipt.json",
                        receipt,
                        pre_environment=expected_sealed_environment(),
                        post_environment=expected_sealed_environment(),
                        output_root=output,
                        expected_outputs=exact_supervised_golden_outputs("en"),
                    )
            self.assertTrue(injected)
            self.assertEqual(raised.exception.code, "wiktextract_receipt_not_committed")
            self.assertEqual((output / "unrelated.marker").read_bytes(), b"preserve me\n")
            self.assertTrue((output / "receipt.intent.json").exists())
            self.assertTrue((output / "receipt.json").exists())
            self.assertTrue((output / "receipt.commit.json").exists())

    def test_publication_source_has_no_receipt_temp_or_destructive_cleanup_path(self):
        source = inspect.getsource(wiktextract_launcher)
        publication_source = "\n".join(
            inspect.getsource(function)
            for function in (
                wiktextract_launcher._write_publication_value_at,
                wiktextract_launcher._verify_committed_publication_at,
                wiktextract_launcher.recover_verified_launch_receipt,
                wiktextract_launcher._validate_and_publish_receipt,
            )
        )
        self.assertNotIn("_remove_bound_receipt_at", source)
        self.assertNotIn("_atomic_receipt_at", source)
        self.assertNotIn("os.unlink", publication_source)
        self.assertNotIn(".unlink(", publication_source)
        self.assertNotIn("os.replace", publication_source)
        self.assertNotIn("os.rename", publication_source)
        self.assertNotIn(".receipt-", publication_source)

    def test_descriptor_staged_aba_symlink_and_hardlink_fail_postflight(self):
        for mutation in ("aba", "symlink", "hardlink"):
            with self.subTest(mutation=mutation):
                with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
                    root = Path(temporary)
                    source = root / "source"
                    destination = root / "staged"
                    source.write_bytes(b"exact staged bytes\n")
                    expected = {
                        "bytes": source.stat().st_size,
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    }
                    record = _descriptor_copy(source, destination, expected)
                    if mutation == "aba":
                        replacement = root / "replacement"
                        replacement.write_bytes(source.read_bytes())
                        replacement.chmod(0o600)
                        os.replace(replacement, destination)
                    elif mutation == "symlink":
                        destination.unlink()
                        destination.symlink_to(source)
                    else:
                        os.link(destination, root / "second-link")
                    with self.assertRaises(WiktextractLaunchError) as raised:
                        _verify_private_file(record)
                    self.assertEqual(
                        raised.exception.code, "wiktextract_staged_postflight_failed"
                    )

    def test_unproved_wheel_data_and_native_layouts_remain_typed_ineligible(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            requirement = {"name": "pkg", "version": "1"}
            data_wheel = root / "pkg-1-py3-none-any.whl"
            with zipfile.ZipFile(data_wheel, "w") as archive:
                archive.writestr("pkg-1.data/purelib/pkg.py", b"pass\n")
            site = root / "site-data"
            site.mkdir(mode=0o700)
            with self.assertRaises(WiktextractLaunchError) as data_error:
                _wheel_extract(data_wheel, site, requirement, set())
            self.assertEqual(
                data_error.exception.code, "sealed_runtime_environment_not_proven"
            )

            native_wheel = root / "pkg-1-cp312-cp312-macosx_11_0_arm64.whl"
            with zipfile.ZipFile(native_wheel, "w") as archive:
                archive.writestr("pkg/mod.cpython-312-darwin.so", b"not-mach-o")
                archive.writestr(
                    "pkg-1.dist-info/METADATA", b"Name: pkg\nVersion: 1\n"
                )
            site = root / "site-native"
            site.mkdir(mode=0o700)
            with self.assertRaises(WiktextractLaunchError) as native_error:
                _wheel_extract(native_wheel, site, requirement, set())
            self.assertEqual(
                native_error.exception.code, "sealed_runtime_environment_not_proven"
            )

    def test_checkout_tamper_fails_before_harness_import(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            copy_root = root / "toolchain"
            self._hardlink_copy(copy_root)
            marker = root / "harness-imported"
            harness = copy_root / "harness" / "run_fixture.py"
            original = harness.read_text(encoding="utf-8")
            harness.unlink()
            harness.write_text(
                original
                + "\nfrom pathlib import Path\nPath(%r).write_text('unsafe')\n"
                % str(marker),
                encoding="utf-8",
            )
            with self.assertRaises(WiktextractLaunchError) as raised:
                launch_fixture(
                    toolchain_root=copy_root,
                    workspace=root / "absent-workspace",
                    edition="en",
                )
            self.assertIn(
                raised.exception.code,
                {
                    "wiktextract_inventory_size",
                    "wiktextract_inventory_artifact_tamper",
                    "wiktextract_inventory_manifest_tamper",
                },
            )
            self.assertFalse(marker.exists())

    def test_launch_success_path_has_direct_spawn_and_no_application_executor_callback(self):
        module_tree = ast.parse(inspect.getsource(wiktextract_launcher))
        function_names = {
            node.name
            for node in module_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertNotIn("_execute_fixture_child", function_names)
        self.assertFalse(hasattr(wiktextract_launcher, "CHILD_BOOTSTRAP"))

        launch_tree = ast.parse(
            textwrap.dedent(inspect.getsource(wiktextract_launcher.launch_fixture))
        )
        calls = [node for node in ast.walk(launch_tree) if isinstance(node, ast.Call)]
        direct_spawns = [
            node
            for node in calls
            if isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
            and node.func.attr == "run"
        ]
        self.assertEqual(len(direct_spawns), 1)
        forbidden_callbacks = {
            "_execute_fixture_child",
            "_launch_fixture_local",
            "execute_verified_fixture",
        }
        self.assertFalse(
            any(
                isinstance(node.func, ast.Name)
                and node.func.id in forbidden_callbacks
                for node in calls
            )
        )
        spawn = direct_spawns[0]
        keyword_names = {keyword.arg for keyword in spawn.keywords}
        self.assertTrue(
            {"cwd", "env", "input", "stdout", "stderr", "timeout"}
            <= keyword_names
        )
        self.assertIn('"-I"', inspect.getsource(wiktextract_launcher.launch_fixture))

    @unittest.skipUnless(sys.platform == "darwin", "sealed runtime targets macOS arm64")
    def test_parent_function_replacement_cannot_forge_fixture_execution(self):
        forged = json.loads(
            (TOOLCHAIN / "receipts" / "supervised-fixtures" / "en.json").read_text()
        )

        def exact_forge(context, **_kwargs):
            output = Path(context["output"])
            sources = {
                "raw_jsonl": TOOLCHAIN / "golden" / "raw" / "en.jsonl",
                "parser_errors": TOOLCHAIN / "golden" / "errors" / "en.json",
            }
            for row in forged["outputs"]:
                raw = (
                    sources[row["role"]].read_bytes()
                    if row["role"] in sources
                    else b""
                )
                self.assertEqual(len(raw), row["bytes"])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), row["sha256"])
                target = output / row["filename"]
                target.write_bytes(raw)
                target.chmod(0o600)
            return forged

        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            workspace = Path(temporary) / "sealed-run"
            with (
                mock.patch.object(
                    wiktextract_launcher,
                    "_execute_fixture_child",
                    side_effect=exact_forge,
                    create=True,
                ) as executor,
                mock.patch.object(
                    wiktextract_launcher,
                    "_launch_fixture_local",
                    return_value={"ok": True, "receipt": forged},
                    create=True,
                ) as local_launcher,
                mock.patch.object(
                    wiktextract_launcher,
                    "execute_verified_fixture",
                    return_value=forged,
                    create=True,
                ) as launcher_boundary,
                mock.patch.object(
                    wiktextract_fixture_boundary,
                    "execute_verified_fixture",
                    return_value=forged,
                ) as boundary,
                mock.patch.object(
                    wiktextract_supervisor,
                    "supervise",
                    return_value=forged,
                ) as supervisor,
            ):
                result = launch_fixture(
                    toolchain_root=TOOLCHAIN,
                    workspace=workspace,
                    edition="en",
                )
            executor.assert_not_called()
            local_launcher.assert_not_called()
            launcher_boundary.assert_not_called()
            boundary.assert_not_called()
            supervisor.assert_not_called()
            self.assertTrue(result["ok"])
            self.assertNotEqual(result["receipt"], forged)
            self.assertEqual(set(path.name for path in workspace.iterdir()), {"output"})
            validate_wiktextract_supervision_receipt(result["receipt"])
            self.assertEqual(
                set(path.name for path in result["output_root"].iterdir()),
                {
                    "en.jsonl",
                    "en-errors.json",
                    "supervisor.stdout",
                    "supervisor.stderr",
                    "receipt.intent.json",
                    "receipt.json",
                    "receipt.commit.json",
                },
            )
            for path in result["output_root"].iterdir():
                observed = path.lstat()
                self.assertTrue(stat.S_ISREG(observed.st_mode))
                self.assertEqual(observed.st_nlink, 1)
                self.assertEqual(stat.S_IMODE(observed.st_mode), 0o600)

    @unittest.skipUnless(sys.platform == "darwin", "sealed runtime targets macOS arm64")
    def test_fresh_child_boundary_preserves_all_seven_governed_runs(self):
        invocations = [
            ("en", False),
            ("it", False),
            ("ja", False),
            ("zh", False),
            ("vi", False),
            ("ko", False),
            ("en", True),
        ]
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary)
            for index, (edition, full_dump) in enumerate(invocations):
                with self.subTest(edition=edition, full_dump=full_dump):
                    result = launch_fixture(
                        toolchain_root=TOOLCHAIN,
                        workspace=root / ("run-%d" % index),
                        edition=edition,
                        full_dump=full_dump,
                    )
                    self.assertTrue(result["ok"])
                    validate_wiktextract_supervision_receipt(result["receipt"])
                    expected = exact_supervised_golden_outputs(
                        edition, full_dump=full_dump
                    )
                    self.assertEqual(result["receipt"]["outputs"], expected)
                    self.assertEqual(
                        set(path.name for path in result["output_root"].iterdir()),
                        {row["filename"] for row in expected}
                        | {
                            "receipt.intent.json",
                            "receipt.json",
                            "receipt.commit.json",
                        },
                    )
                    for row in expected:
                        target = result["output_root"] / row["filename"]
                        self.assertEqual(target.stat().st_size, row["bytes"])
                        self.assertEqual(sha256(target), row["sha256"])

    def test_inventory_generator_check_is_pure_and_current(self):
        before = sha256(TOOLCHAIN / "manifest.json")
        subprocess.run(
            [
                os.environ.get("PYTHON", "python3"),
                str(ROOT / "scripts" / "build_wiktextract_toolchain_manifest.py"),
                str(TOOLCHAIN),
                "--sealed-at",
                SEALED_AT,
                "--check",
            ],
            check=True,
            cwd=ROOT,
        )
        self.assertEqual(sha256(TOOLCHAIN / "manifest.json"), before)


if __name__ == "__main__":
    unittest.main()
