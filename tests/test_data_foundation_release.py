import copy
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.corpus import CORPUS_SCHEMA_VERSION
from hapa_language.events import canonical_json
from scripts.data_foundation_release import (
    EXPECTED_REAL,
    EvidenceSealError,
    GOLDEN_SCHEMA,
    REAL_ROOT,
    SCALE_BASELINE_AUDIT_FILENAME,
    SCALE_POST_RESTORE_AUDIT_FILENAME,
    SCALE_SCHEMA,
    _markdown_golden,
    _markdown_scale,
    _scale_audit_filename,
    _sha_json,
    _write_evidence_pair,
    audit_real_oracle,
    build_scale_security_report,
    run_golden_journey,
)


class DataFoundationEvidenceWriterTests(unittest.TestCase):
    def test_scale_filename_preserves_pre_and_post_restore_receipts(self):
        self.assertEqual(
            _scale_audit_filename({"real_full_data_backup": {"status": "blocked"}}),
            SCALE_BASELINE_AUDIT_FILENAME,
        )
        self.assertEqual(
            _scale_audit_filename(
                {
                    "real_full_data_backup": {
                        "status": "manifest_digest_verified_read_only"
                    }
                }
            ),
            SCALE_POST_RESTORE_AUDIT_FILENAME,
        )

    def test_evidence_pair_is_idempotent_but_never_overwrites(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "receipt.json"
            _write_evidence_pair(path, {"status": "first"}, "# First\n")
            _write_evidence_pair(path, {"status": "first"}, "# First\n")
            with self.assertRaisesRegex(
                EvidenceSealError, "evidence_path_already_sealed"
            ):
                _write_evidence_pair(path, {"status": "second"}, "# Second\n")
            self.assertEqual(json.loads(path.read_text()), {"status": "first"})
            self.assertEqual(path.with_suffix(".md").read_text(), "# First\n")


class DataFoundationGoldenReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.golden = run_golden_journey()

    def test_complete_journey_is_candidate_only_and_nonpublishing(self):
        value = self.golden
        self.assertEqual(value["schema_version"], GOLDEN_SCHEMA)
        self.assertEqual(value["status"], "passed", value.get("blockers"))
        self.assertTrue(value["candidate_only"])
        self.assertFalse(value["accepted_for_teaching"])
        self.assertFalse(value["publication_side_effect"])
        self.assertFalse(value["network_used"])
        self.assertFalse(value["socket_bound"])
        self.assertEqual(value["discovery"]["direction_count"], 30)
        self.assertEqual(value["discovery"]["candidate_count"], 30)
        self.assertEqual(value["discovery"]["classifications_exercised"], 30)
        self.assertEqual(value["production_readiness"]["direction_count"], 30)
        self.assertEqual(
            value["production_readiness"]["resource_gap_direction_count"], 30
        )
        self.assertEqual(value["production_readiness"]["candidate_count"], 0)
        self.assertEqual(
            value["value_and_triage"]["calibration_status"], "pair_uncalibrated"
        )
        self.assertEqual(value["value_and_triage"]["decision_status"], "evidence_pending")
        self.assertFalse(value["mark_and_draft"]["marking_allowed"])
        self.assertEqual(value["mark_and_draft"]["forge_status"], "blocked")
        self.assertFalse(value["mark_and_draft"]["authoritative_card_created"])

    def test_backup_delete_restore_and_requery_executed(self):
        backup = self.golden["backup_restore"]
        self.assertTrue(backup["verified"])
        self.assertTrue(backup["deleted_before_restore"])
        self.assertTrue(backup["offline_restored"])
        self.assertTrue(backup["restored_integrity"])
        self.assertTrue(backup["opportunity_requery_equal"])
        self.assertEqual(backup["corpus_schema_version"], CORPUS_SCHEMA_VERSION)
        self.assertTrue(backup["score_receipt_requery_equal"])
        self.assertTrue(backup["opportunity_index_restored"])
        self.assertEqual(backup["format"], "hapa.language.full-data-backup.v3")

    def test_adversarial_matrix_is_truth_labelled_not_blanket_passed(self):
        statuses = {
            row["test_id"]: row["status"] for row in self.golden["security_probes"]
        }
        expected = {
            "streaming-import",
            "concurrent-readers",
            "cursor-pagination",
            "cancel-restart",
            "backup-delete-restore",
            "path-traversal",
            "symlink",
            "archive",
            "malformed-tsv",
            "unicode-byte-preservation",
            "ssrf-caller-url",
            "moving-ref",
            "backup-tamper",
            "oversize-row",
            "decompression-bomb",
        }
        self.assertEqual(set(statuses), expected)
        self.assertEqual(statuses["archive"], "not_applicable_by_design")
        self.assertEqual(
            statuses["decompression-bomb"], "not_applicable_by_design"
        )
        self.assertTrue(
            all(status in {"passed", "not_applicable_by_design"} for status in statuses.values())
        )

    def test_receipt_is_canonical_and_repeatable(self):
        basis = copy.deepcopy(self.golden)
        supplied = basis.pop("receipt_sha256")
        self.assertEqual(supplied, _sha_json(basis))
        repeat = run_golden_journey()
        self.assertEqual(repeat, self.golden)

    def test_private_canary_is_absent_from_public_receipt(self):
        scan = self.golden["private_canary_scan"]
        self.assertEqual(scan["status"], "passed")
        self.assertEqual(scan["matches"], [])
        serialized = canonical_json(self.golden)
        self.assertNotIn("HAPA_PRIVATE_CANARY_", serialized)

    def test_markdown_keeps_fixture_and_blocked_card_truth(self):
        rendered = _markdown_golden(self.golden)
        self.assertIn("bounded synthetic engineering fixture", rendered)
        self.assertIn("authoritative Card created: `False`", rendered)
        self.assertIn("`decompression-bomb`: `not_applicable_by_design`", rendered)


class DataFoundationRealOracleTests(unittest.TestCase):
    def test_missing_oracle_is_a_typed_blocker(self):
        with tempfile.TemporaryDirectory() as root:
            result = audit_real_oracle(Path(root) / "absent", deep_scan=False)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(
            result["blockers"][0]["blocker_code"], "real_oracle_unavailable"
        )
        basis = dict(result)
        supplied = basis.pop("receipt_sha256")
        self.assertEqual(supplied, _sha_json(basis))

    @unittest.skipUnless(REAL_ROOT.is_dir(), "frozen real oracle is unavailable")
    def test_fast_real_receipt_and_corpus_facts_match_exact_oracle(self):
        result = audit_real_oracle(REAL_ROOT, deep_scan=False)
        self.assertEqual(result["status"], "verified", result.get("mismatches"))
        observed = result["observed"]
        for key in (
            "physical_data_blob_count",
            "total_byte_length",
            "physical_row_count",
            "logical_inventory_row_count",
            "pair_tsv_count",
            "wordlist_count",
            "duplicate_rows",
            "anomaly_rows",
            "anomaly_fact_count",
            "anomaly_occurrences",
        ):
            self.assertEqual(observed[key], EXPECTED_REAL[key], key)
        self.assertTrue(
            result["italian_target_boundary"]["all_anomaly_rows_are_italian_target"]
        )
        self.assertEqual(
            result["split_english_wordlist_boundary"]["status"],
            "reviewed_attestation_not_fresh_rederivation",
        )
        self.assertEqual(
            result["deep_scan_status"],
            "not_rederived_in_fast_mode_expected_oracle_only",
        )

    def test_scale_report_carries_matrix_limits_scans_and_blockers(self):
        golden = DataFoundationGoldenReleaseTests.golden
        report = build_scale_security_report(
            real_root=REAL_ROOT,
            golden=golden,
            deep_scan=False,
        )
        self.assertEqual(report["schema_version"], SCALE_SCHEMA)
        self.assertIn(report["status"], {"passed", "passed_with_external_blockers"})
        self.assertEqual(
            report["exact_limits"]["real_oracle_physical_rows"], 18_882_228
        )
        self.assertEqual(
            report["exact_limits"]["real_oracle_physical_data_blobs"], 27
        )
        self.assertEqual(
            report["exact_limits"]["corpus_schema_version"],
            CORPUS_SCHEMA_VERSION,
        )
        self.assertEqual(report["engineering_matrix"]["concurrency"], "passed")
        self.assertEqual(
            report["adversarial_matrix"]["decompression-bomb"],
            "not_applicable_by_design",
        )
        self.assertEqual(report["package_secret_scan"]["status"], "passed")
        rendered = _markdown_scale(report)
        self.assertIn("Real full-data backup control", rendered)
        self.assertIn("Same-device custody is not device-loss protection", rendered)
        self.assertIn("Blockers and limits", rendered)
        basis = dict(report)
        supplied = basis.pop("receipt_sha256")
        self.assertEqual(supplied, _sha_json(basis))


if __name__ == "__main__":
    unittest.main()
