import copy
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from hapa_language.cli import main
from hapa_language.service import ROUTE_INVENTORY
from hapa_language.source_locks import (
    EXPECTED_MANIFEST_DIGESTS,
    SourceLockError,
    evaluate_tatoeba_source_lock,
    load_source_lock_bundle,
    manifest_digest,
    source_lock_status,
    validate_tatoeba_source_lock,
    validate_wiktextract_toolchain_lock,
    validate_wiktionary_source_lock,
)


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


class SourceLockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = load_source_lock_bundle(DATA)

    def test_exact_manifests_validate_without_mutating_inputs(self):
        for name, validator in (
            ("wiktionary", validate_wiktionary_source_lock),
            ("tatoeba", validate_tatoeba_source_lock),
            ("wiktextract", validate_wiktextract_toolchain_lock),
        ):
            with self.subTest(lock=name):
                value = self.bundle[name]
                before = copy.deepcopy(value)
                normalized = validator(value)
                self.assertEqual(value, before)
                self.assertEqual(normalized, before)
                self.assertIsNot(normalized, value)
                self.assertEqual(
                    manifest_digest(value), EXPECTED_MANIFEST_DIGESTS[value["lock_id"]]
                )

    def test_wiktionary_lock_is_exact_dated_six_member_rights_closure(self):
        lock = self.bundle["wiktionary"]
        self.assertEqual(len(lock["members"]), 6)
        self.assertEqual(
            sum(row["expected_bytes"] for row in lock["members"]),
            lock["expected_xml_total_bytes"],
        )
        self.assertEqual(lock["expected_xml_total_bytes"], 2161677694)
        self.assertEqual(lock["expected_total_bytes"], 2161846753)
        self.assertEqual(
            [row["hapa_language"] for row in lock["members"]],
            ["en", "it", "ja", "zh", "vi", "ko"],
        )
        for member in lock["members"]:
            self.assertIn("/20260701/", member["url"])
            self.assertNotIn("latest", member["url"])
            self.assertEqual(member["dumpstatus_expected"], "done")
            self.assertRegex(member["publisher_sha1"], r"^[0-9a-f]{40}$")
        self.assertEqual(
            lock["rights"]["license_plane"],
            "wikimedia_wiktionary_text_sharealike",
        )
        self.assertTrue(lock["rights"]["contributor_history_required"])
        self.assertFalse(lock["rights"]["non_text_media_included"])
        self.assertFalse(lock["acquisition"]["source_bytes_acquired"])
        self.assertEqual(lock["custody"]["artifact_member_count"], 18)
        self.assertEqual(lock["custody"]["relation_count"], 6)
        self.assertEqual(lock["custody"]["metadata_total_bytes"], 169059)
        self.assertEqual(lock["custody"]["cohort_total_bytes"], 2161846753)
        self.assertEqual(
            {row["hapa_language"]: row["dumpstatus_job"] for row in lock["members"]},
            {
                "en": "articlesdumprecombine",
                "it": "articlesdump",
                "ja": "articlesdump",
                "zh": "articlesdumprecombine",
                "vi": "articlesdump",
                "ko": "articlesdump",
            },
        )
        siteinfo = lock["extraction_dependency_recommendation"]
        self.assertEqual(siteinfo["dumpstatus_job"], "namespacesv2")
        self.assertEqual(siteinfo["member_count"], 6)
        self.assertEqual(siteinfo["expected_total_bytes"], 43052)
        self.assertFalse(siteinfo["included_in_source_custody_cohort"])
        self.assertFalse(siteinfo["acquisition_allowed_by_this_lock"])

    def test_wiktionary_job_and_raw_metadata_pin_tamper_fail_closed(self):
        for language, replacement in (("en", "articlesdump"), ("it", "articlesdumprecombine")):
            changed = copy.deepcopy(self.bundle["wiktionary"])
            member = next(row for row in changed["members"] if row["hapa_language"] == language)
            member["dumpstatus_job"] = replacement
            changed["manifest_sha256"] = manifest_digest(changed)
            with self.subTest(language=language), self.assertRaises(SourceLockError):
                validate_wiktionary_source_lock(changed)
        changed = copy.deepcopy(self.bundle["wiktionary"])
        changed["members"][0]["dumpstatus_sha256"] = "0" * 64
        changed["manifest_sha256"] = manifest_digest(changed)
        with self.assertRaises(SourceLockError):
            validate_wiktionary_source_lock(changed)

    def test_tatoeba_lock_closes_33_members_and_fifteen_direct_pairs(self):
        lock = self.bundle["tatoeba"]
        self.assertEqual(len(lock["members"]), 33)
        self.assertEqual(
            sum(row["expected_bytes"] for row in lock["members"]), 79226214
        )
        roles = {}
        for member in lock["members"]:
            roles[member["role"]] = roles.get(member["role"], 0) + 1
            self.assertRegex(member["etag"], r'^"[0-9a-f]+-[0-9a-f]+"$')
        self.assertEqual(
            roles,
            {
                "sentences_detailed": 6,
                "sentence_base_lineage": 6,
                "sentence_tags": 6,
                "direct_pair_links": 15,
            },
        )
        mandarin = next(
            row for row in lock["languages"] if row["hapa_language"] == "zh"
        )
        self.assertEqual(mandarin["source_language"], "cmn")
        self.assertEqual(mandarin["scope"], "Mandarin_only_not_all_Chinese")
        self.assertEqual(
            mandarin["scope_status"], "human_product_authority_required"
        )

    def test_tatoeba_checksum_absence_is_debt_never_a_transport_waiver(self):
        lock = self.bundle["tatoeba"]
        publisher = lock["publisher_digest"]
        self.assertEqual(publisher["status"], "not_published")
        self.assertIsNone(publisher["algorithm"])
        self.assertIsNone(publisher["value"])
        self.assertFalse(publisher["transport_validators_are_cryptographic_digests"])
        self.assertFalse(publisher["agent_waiver_allowed"])
        for debt in lock["debts"]:
            self.assertFalse(debt["automatic_waiver_allowed"])
        self.assertFalse(lock["acquisition"]["human_checksum_authority_recorded"])
        self.assertFalse(
            lock["acquisition"]["human_mandarin_scope_authority_recorded"]
        )

    def test_tatoeba_expiry_fails_closed_without_network_or_implicit_renewal(self):
        lock = self.bundle["tatoeba"]
        current = evaluate_tatoeba_source_lock(
            lock, at=datetime(2026, 7, 18, 5, 59, 59, tzinfo=timezone.utc)
        )
        self.assertEqual(current["state"], "locked_human_authority_required")
        self.assertTrue(current["lock_current"])
        self.assertFalse(current["acquisition_eligible"])
        expired = evaluate_tatoeba_source_lock(
            lock, at=datetime(2026, 7, 18, 6, 0, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(expired["state"], "expired_relock_required")
        self.assertFalse(expired["lock_current"])
        self.assertIn(
            "cohort_lock_expired_relock_required", expired["reason_codes"]
        )
        self.assertFalse(expired["network_used"])
        self.assertFalse(expired["state_mutated"])

    def test_tatoeba_transport_drift_missing_and_extra_members_fail_closed(self):
        lock = self.bundle["tatoeba"]
        exact = copy.deepcopy(lock["members"])
        matched = evaluate_tatoeba_source_lock(
            lock,
            at=datetime(2026, 7, 17, 5, 0, 0, tzinfo=timezone.utc),
            observed_members=exact,
        )
        self.assertFalse(matched["cohort_drifted"])
        changed = copy.deepcopy(exact)
        changed[0]["expected_bytes"] += 1
        drifted = evaluate_tatoeba_source_lock(
            lock,
            at=datetime(2026, 7, 17, 5, 0, 0, tzinfo=timezone.utc),
            observed_members=changed,
        )
        self.assertEqual(drifted["state"], "drifted_relock_required")
        self.assertEqual(drifted["drifted_member_ids"], [changed[0]["member_id"]])
        self.assertFalse(drifted["acquisition_eligible"])
        incomplete = copy.deepcopy(exact[:-1])
        incomplete.append(
            {
                **copy.deepcopy(exact[-1]),
                "member_id": "tatoeba:extra:links:20260711",
            }
        )
        invalid = evaluate_tatoeba_source_lock(
            lock,
            at=datetime(2026, 7, 17, 5, 0, 0, tzinfo=timezone.utc),
            observed_members=incomplete,
        )
        self.assertIn("cohort_member_missing", invalid["reason_codes"])
        self.assertIn("cohort_member_extra", invalid["reason_codes"])

    def test_manifest_tamper_fails_even_if_attacker_recomputes_inner_digest(self):
        cases = []
        wiktionary = copy.deepcopy(self.bundle["wiktionary"])
        wiktionary["members"][0]["expected_bytes"] += 1
        wiktionary["expected_xml_total_bytes"] += 1
        wiktionary["expected_total_bytes"] += 1
        wiktionary["capacity"]["caps_bytes"]["compressed_source"] += 1
        wiktionary["manifest_sha256"] = manifest_digest(wiktionary)
        cases.append((validate_wiktionary_source_lock, wiktionary))

        tatoeba = copy.deepcopy(self.bundle["tatoeba"])
        tatoeba["members"][0]["etag"] = '"6a51e242-deadbeef"'
        tatoeba["manifest_sha256"] = manifest_digest(tatoeba)
        cases.append((validate_tatoeba_source_lock, tatoeba))

        toolchain = copy.deepcopy(self.bundle["wiktextract"])
        toolchain["wheel_lock"]["transitive_wheels"] = [
            {"name": "fabricated", "sha256": "0" * 64}
        ]
        toolchain["manifest_sha256"] = manifest_digest(toolchain)
        cases.append((validate_wiktextract_toolchain_lock, toolchain))

        for validator, value in cases:
            with self.subTest(lock=value["lock_id"]):
                with self.assertRaises(SourceLockError):
                    validator(value)

    def test_toolchain_closes_fixture_execution_and_retains_production_debt(self):
        lock = self.bundle["wiktextract"]
        commits = {row["name"]: row["commit_oid"] for row in lock["sources"]}
        self.assertEqual(
            commits,
            {
                "wiktextract": "e62056b1f7954ce7b17730606bfa7707b63af3cd",
                "wikitextprocessor": "e7887d54f58ea8a33318dbecb8317bba5e62b933",
                "mediawiki-extensions-Scribunto": "d35ca1f8d5fd23f1a9915e497cc00cac238f28c4",
            },
        )
        self.assertEqual(lock["runtime"]["python_version"], "3.12.11")
        self.assertRegex(lock["runtime"]["artifact_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(lock["wheel_lock"]["runtime_wheel_count"], 29)
        self.assertEqual(lock["wheel_lock"]["wheelhouse_artifact_count"], 31)
        self.assertTrue(lock["wheel_lock"]["clean_offline_install_proven"])
        self.assertEqual(lock["artifact_inventory"]["artifact_count"], 184)
        self.assertTrue(lock["fixture_execution_eligible"])
        self.assertTrue(
            lock["execution_profile"]["process_tree_rss_supervisor_enforced"]
        )
        self.assertEqual(
            lock["execution_profile"]["process_tree_rss_limit_bytes"],
            1_073_741_824,
        )
        self.assertTrue(
            lock["execution_profile"]["recursive_descendants_accounted"]
        )
        self.assertTrue(
            lock["execution_profile"]["full_dump_num_processes_one_is_inline"]
        )
        self.assertTrue(
            lock["execution_profile"]["thesaurus_num_processes_one_is_inline"]
        )
        self.assertEqual(
            lock["execution_profile"]["offline_bzip2_backend"],
            "python_bz2_open_forced",
        )
        self.assertEqual(
            lock["execution_profile"]["offline_wikidata_behavior"],
            "OfflineDependencyError",
        )
        self.assertEqual(
            lock["execution_profile"]["offline_commons_redirect_behavior"],
            "fixture_not_applicable_no_audio_records_production_requires_local_redirect_map",
        )
        self.assertTrue(
            lock["execution_profile"][
                "application_executor_callback_absent_from_success_path"
            ]
        )
        self.assertFalse(
            lock["execution_profile"][
                "arbitrary_code_execution_inside_trusted_launcher_process_resisted"
            ]
        )
        for guarantee in (
            "launcher_current_boundary_custody_manifest_bound",
            "complete_execution_boundary_current_custody_manifest_bound",
            "complete_receipt_validated_before_intent_receipt_commit_publication",
            "receipt_control_files_direct_final_name_no_clobber",
            "receipt_control_files_device_inode_mode_link_count_length_sha256_verified",
            "receipt_control_file_and_directory_fsync_each_transition",
            "commit_binds_directory_intent_receipt_and_outputs",
            "committed_publication_reverified_before_success",
            "committed_publication_recovery_reverifies_after_directory_fsync",
            "publication_failure_preserves_transaction_for_recovery",
            "receipt_protocol_has_no_unlink_rename_or_replace",
            "stage_cleanup_gates_publication_transaction",
        ):
            self.assertTrue(lock["execution_profile"][guarantee])
        self.assertFalse(
            lock["execution_profile"][
                "historical_release_packet_executable_authority"
            ]
        )
        self.assertEqual(
            lock["rights"]["nltk_words_policy"],
            "public_domain_exact_words_zip_en_fileid",
        )
        self.assertFalse(lock["production_execution_eligible"])
        self.assertFalse(lock["execution_eligible"])
        self.assertFalse(lock["source_bytes_acquired"])
        self.assertEqual(
            {row["code"] for row in lock["debts"]},
            {
                "locked_dump_template_module_dependency_fixed_point_not_acquired",
                "locked_namespacesv2_siteinfo_companion_not_acquired",
                "locked_commons_sound_redirect_map_not_acquired",
                "production_scale_extraction_and_memory_envelope_not_proven",
                "production_streaming_sharded_checkpointed_canonicalization_not_proven",
            },
        )
        encoded = json.dumps(lock).lower()
        for placeholder in ("todo", "tbd", "placeholder", "fake_hash"):
            self.assertNotIn(placeholder, encoded)

    def test_status_projection_is_deterministic_pure_and_truth_bounded(self):
        at = datetime(2026, 7, 17, 5, 0, 0, tzinfo=timezone.utc)
        first = source_lock_status(data_root=DATA, at=at)
        second = source_lock_status(data_root=DATA, at=at)
        self.assertEqual(first, second)
        self.assertTrue(first["read_only"])
        self.assertFalse(first["network_used"])
        self.assertFalse(first["state_mutated"])
        self.assertFalse(first["source_bytes_acquired"])
        self.assertFalse(first["human_authority_claimed"])
        self.assertEqual(
            first["schema_version"], "hapa.language.source-lock-status.v3"
        )
        self.assertFalse(first["locks"]["tatoeba"]["acquisition_eligible"])
        self.assertFalse(first["locks"]["wiktextract"]["execution_eligible"])
        self.assertTrue(
            first["locks"]["wiktextract"]["fixture_execution_eligible"]
        )
        self.assertTrue(
            first["locks"]["wiktextract"]["checkout_custody_verified"]
        )
        self.assertIsNone(
            first["locks"]["wiktextract"]["checkout_custody_failure_code"]
        )
        self.assertTrue(
            first["locks"]["wiktextract"]["fixture_process_tree_rss_enforced"]
        )
        self.assertEqual(
            first["locks"]["wiktextract"][
                "fixture_process_tree_rss_limit_bytes"
            ],
            1_073_741_824,
        )
        self.assertFalse(
            first["locks"]["wiktextract"]["production_execution_eligible"]
        )
        self.assertRegex(first["status_sha256"], r"^[0-9a-f]{64}$")

    def test_status_never_projects_fixture_eligibility_without_live_checkout(self):
        at = datetime(2026, 7, 17, 5, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "no-toolchain-custody"
            status = source_lock_status(
                data_root=DATA, toolchain_root=missing, at=at
            )
        projected = status["locks"]["wiktextract"]
        self.assertFalse(projected["checkout_custody_verified"])
        self.assertFalse(projected["fixture_execution_eligible"])
        self.assertEqual(
            projected["state"],
            "checkout_custody_unverified_production_blocked",
        )
        self.assertEqual(
            projected["checkout_custody_failure_code"],
            "wiktextract_inventory_root",
        )

    def test_cli_and_api_inventory_expose_only_read_only_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state-must-not-be-created"
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                [
                    "--state-root",
                    str(state),
                    "--data-root",
                    str(DATA),
                    "data",
                    "source-locks",
                    "status",
                ],
                stdin=io.StringIO(""),
                stdout=stdout,
                stderr=stderr,
            )
            self.assertEqual(code, 0, stderr.getvalue())
            value = json.loads(stdout.getvalue())
            self.assertTrue(value["read_only"])
            self.assertFalse(value["network_used"])
            self.assertFalse(value["state_mutated"])
            self.assertFalse(state.exists())
        route = next(
            row
            for row in ROUTE_INVENTORY
            if row[0] == "GET" and row[1] == "/v1/data-foundation/source-locks"
        )
        self.assertEqual(route, ("GET", route[1], "protected", False, "available"))


if __name__ == "__main__":
    unittest.main()
