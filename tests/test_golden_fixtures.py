import copy
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import canonical_json
from hapa_language.service import HapaLanguageService

from tests.golden_fixtures import (
    FIXTURE_ROOT,
    GoldenFixtureError,
    assert_surface_equality,
    audit_browser_contract,
    audit_fixture_set,
    audit_value,
    browser_payload,
    canonical_digest,
    fixture_bytes,
    json_pointer_set,
    normalization_contract,
    normalize_dynamic,
    run_api_story,
    run_cli_story,
    run_core_story,
    sha256_bytes,
    verify_canonical_encoding,
    verify_payload_digest,
)


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_SHA256 = "76ef5eeb4dc39e021cd92e4579c0cfefb9c35e498671d91486688d8c1cab867a"


class GoldenFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_set = audit_fixture_set()
        cls.story = cls.fixture_set["payloads"]["c01_story.json"]
        cls.tamper = cls.fixture_set["payloads"]["tamper_cases.json"]
        cls.contract = normalization_contract(cls.story)
        cls.temporary = tempfile.TemporaryDirectory()
        state_root = Path(cls.temporary.name)
        cls.core = run_core_story(cls.story, state_root / "core")
        cls.cli = run_cli_story(cls.story, state_root / "cli")
        cls.api = run_api_story(cls.story, state_root / "api")
        cls.normalized_trace = assert_surface_equality(
            {
                "application_core": cls.core.trace,
                "json_cli": cls.cli.trace,
                "protected_api": cls.api.trace,
            },
            cls.contract,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @staticmethod
    def result(trace, operation):
        matches = [item["result"] for item in trace if item["operation"] == operation]
        if len(matches) != 1:
            raise AssertionError("expected one trace result for %s" % operation)
        return matches[0]

    def test_manifest_is_a_complete_canonical_privacy_and_rights_audit(self):
        manifest_path = FIXTURE_ROOT / "manifest.json"
        self.assertEqual(sha256_bytes(manifest_path.read_bytes()), MANIFEST_SHA256)
        self.assertEqual(
            set(self.fixture_set["payloads"]),
            {"c01_story.json", "tamper_cases.json"},
        )
        manifest = self.fixture_set["manifest"]
        self.assertEqual(
            manifest["manifest_metadata"]["truth_status"],
            "engineering_fixture_candidate_content_not_accepted_for_teaching",
        )
        for entry in manifest["payload_files"]:
            self.assertEqual(entry["license"]["id"], "MIT")
            self.assertFalse(entry["privacy"]["contains_media_bytes"])
            self.assertFalse(entry["privacy"]["contains_personal_data"])
            self.assertFalse(entry["privacy"]["contains_raw_learner_data"])
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(self.story["privacy_boundary"]["fixture_only_synthetic_actor"])
        self.assertEqual(
            self.story["commands"]["synthetic_learner_id"],
            "learner:fixture-only-c01-golden",
        )
        self.assertFalse(self.story["candidate"]["accepted_for_teaching"])
        self.assertFalse(self.story["privacy_boundary"]["raw_learner_content_present"])
        self.assertFalse(
            self.story["media_offline_boundary"]["fixture_contains_media_bytes"]
        )

    def test_full_trace_has_one_canonical_oracle_across_core_api_and_cli(self):
        expected = self.story["oracle"]
        self.assertEqual(len(self.normalized_trace), expected["trace_result_count"])
        self.assertEqual(
            canonical_digest(self.normalized_trace),
            expected["normalized_story_trace_sha256"],
        )
        card = self.result(self.core.trace, "card.read")
        graph = self.result(self.core.trace, "graph.read")
        self.assertEqual(canonical_digest(card), expected["card_detail_sha256"])
        self.assertEqual(canonical_digest(graph), expected["graph_detail_sha256"])
        self.assertTrue(self.core.evidence["shared_core"])
        self.assertTrue(self.cli.evidence["json_cli"])
        self.assertTrue(self.cli.evidence["one_json_line_per_operation"])
        self.assertTrue(self.api.evidence["protected_api"])
        self.assertEqual(self.api.evidence["unauthorized_card_status"], 401)

        normalized_core = normalize_dynamic(self.core.trace, self.contract)
        normalized_api = normalize_dynamic(self.api.trace, self.contract)
        normalized_cli = normalize_dynamic(self.cli.trace, self.contract)
        self.assertEqual(canonical_json(normalized_core), canonical_json(normalized_api))
        self.assertEqual(canonical_json(normalized_core), canonical_json(normalized_cli))

    def test_browser_payload_uses_the_same_oracle_and_truthful_degraded_state(self):
        browser = browser_payload(self.api.trace)
        card_detail = self.result(self.core.trace, "card.read")
        self.assertEqual(browser["canonical_detail"], card_detail)
        self.assertEqual(browser["selected_bundle"]["card"], card_detail["card"])
        self.assertEqual(browser["selected_bundle"]["graph"], card_detail["graph"])
        self.assertEqual(browser["selected_bundle"]["claims"], card_detail["claims"])
        self.assertFalse(browser["selected_bundle"]["partial"])
        self.assertEqual(
            audit_browser_contract(self.story),
            {
                "browser_consumes_protected_card_detail": True,
                "browser_consumes_protected_graph": True,
                "offline_state_visible": True,
                "text_only_degraded_state_visible": True,
            },
        )

        card = card_detail["card"]
        boundary = self.story["media_offline_boundary"]
        self.assertEqual(card["availability"]["state"], "partial")
        self.assertEqual(card["availability"]["media"], boundary["media_availability"])
        self.assertTrue(
            card["availability"]["gaps"][boundary["licensed_media_gap_key"]].startswith(
                "missing:"
            )
        )
        self.assertIn(boundary["lesson_variant"], card["lesson"]["variants"])
        started = self.result(self.core.trace, "lesson.start")["lesson"]
        self.assertEqual(
            started["capability_requirements"],
            {"camera": False, "microphone": False, "network": False},
        )
        self.assertFalse(started["english_required"])
        with tempfile.TemporaryDirectory() as state:
            disabled = HapaLanguageService(
                data_root=ROOT / "data", state_root=state, sync_runtime=None
            ).status()["replication"]
        self.assertEqual(disabled["status"], boundary["peer_runtime_when_disabled"])
        self.assertFalse(disabled["acknowledged"])

    def test_competing_claims_and_coded_private_attempt_remain_bounded(self):
        detail = self.result(self.core.trace, "card.read")
        expected_claims = self.story["competing_claims"]
        claims = detail["claims"]["claims"]
        claim_ids = [claim["identity"]["global_id"] for claim in claims]
        self.assertEqual(
            sorted(claim_ids),
            sorted(expected_claims["coexisting_candidate_claim_ids"]),
        )
        self.assertEqual(len({canonical_json(claim["object"]) for claim in claims}), 2)
        for claim in claims:
            self.assertIn(
                expected_claims["required_validation_facet"],
                [facet["facet"] for facet in claim["validation_facets"]],
            )
            self.assertNotIn(
                "accepted_for_teaching",
                [facet["facet"] for facet in claim["validation_facets"]],
            )
        self.assertIn(
            "Competing analyses",
            detail["card"]["extensions"]["hapa.language.truth-reason"],
        )
        self.assertFalse(expected_claims["teaching_acceptance_inferred"])

        completed = self.result(self.core.trace, "lesson.complete")["lesson"]
        practice = self.result(self.core.trace, "practice.record")["practice"]
        terminal = self.story["expected_terminal_truth"]
        self.assertEqual(completed["status"], terminal["lesson_status"])
        self.assertEqual(completed["completion_quality"], terminal["completion_quality"])
        self.assertFalse(completed["completion_summary"]["mastery_claimed"])
        self.assertFalse(terminal["pedagogical_success_claimed"])
        self.assertEqual(completed["delayed_review"]["status"], terminal["review_status"])
        self.assertEqual(practice["privacy_class"], terminal["practice_privacy_class"])
        self.assertEqual(practice["export_class"], terminal["practice_export_class"])
        self.assertEqual(practice["credit_status"], terminal["practice_credit_status"])
        self.assertEqual(practice["truth_state"], terminal["truth_state"])
        self.assertEqual(practice["attempt"]["outcome"], "partial")
        self.assertFalse(practice["credit_receipt"]["pedagogical_proof"])
        self.assertFalse(practice["credit_receipt"]["independent_verification"])
        self.assertEqual(
            practice["evidence_custody"],
            self.story["privacy_boundary"]["stored_custody"],
        )
        self.assertEqual(
            sorted(practice["attempt"]),
            sorted(self.story["privacy_boundary"]["allowed_attempt_fields"]),
        )
        self.assertNotIn("private_evidence", practice)
        self.assertNotIn("accepted_for_teaching", detail["card"]["validation_facets"])

    def test_every_declared_tamper_case_fails_closed(self):
        entries = {
            entry["path"]: entry for entry in self.fixture_set["manifest"]["payload_files"]
        }
        cases = {case["id"]: case for case in self.tamper["cases"]}
        handled = set()

        case = cases["api_card_identity_divergence"]
        mutation = case["mutation"]
        divergent = json_pointer_set(
            self.api.trace, mutation["json_pointer"], mutation["replacement"]
        )
        with self.assertRaisesRegex(GoldenFixtureError, "surface_divergence"):
            assert_surface_equality(
                {"application_core": self.core.trace, "protected_api": divergent},
                self.contract,
            )
        handled.add(case["id"])

        case = cases["card_oracle_digest_substitution"]
        mutation = case["mutation"]
        drifted_story = json_pointer_set(
            self.story, mutation["json_pointer"], mutation["replacement"]
        )
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            verify_payload_digest(entries[case["target"]], fixture_bytes(drifted_story))
        handled.add(case["id"])

        case = cases["raw_learner_field_injection"]
        mutation = case["mutation"]
        private_story = json_pointer_set(
            self.story, mutation["json_pointer"], mutation["replacement"]
        )
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            audit_value(private_story)
        handled.add(case["id"])

        case = cases["unlicensed_media_byte_injection"]
        mutation = case["mutation"]
        media_story = json_pointer_set(
            self.story, mutation["json_pointer"], mutation["replacement"]
        )
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            audit_value(media_story)
        handled.add(case["id"])

        case = cases["manifest_payload_byte_drift"]
        encoded = (FIXTURE_ROOT / case["target"]).read_bytes() + b" "
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            verify_payload_digest(entries[case["target"]], encoded)
        handled.add(case["id"])

        case = cases["pretty_printed_payload_substitution"]
        indented = (
            json.dumps(self.story, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            verify_canonical_encoding(self.story, indented)
        handled.add(case["id"])

        case = cases["secret_value_injection"]
        mutation = case["mutation"]
        secret_story = json_pointer_set(
            self.story,
            mutation["json_pointer"],
            "Bearer " + "syntheticFixtureToken123",
        )
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            audit_value(secret_story)
        handled.add(case["id"])

        case = cases["manifest_license_removal"]
        mutation = case["mutation"]
        unlicensed_manifest = json_pointer_set(
            self.fixture_set["manifest"],
            mutation["json_pointer"],
            mutation["replacement"],
        )
        with self.assertRaisesRegex(GoldenFixtureError, case["expected_error"]):
            audit_fixture_set(manifest_override=unlicensed_manifest)
        handled.add(case["id"])

        self.assertEqual(handled, set(cases))
        self.assertEqual(len(handled), 8)

    def test_normalization_is_exact_path_replacement_not_recursive_deletion(self):
        normalized = normalize_dynamic(self.core.trace, self.contract)
        rendered = canonical_json(normalized)
        self.assertIn("<dynamic-rfc3339-timestamp>", rendered)
        self.assertIn("<dynamic-private-ledger-receipt-digest>", rendered)
        self.assertIn("urn:hapa:language:event:", rendered)
        self.assertIn("lesson:fixture-only-c01-golden", rendered)
        self.assertIn('"version":11', rendered)

        unsupported = copy.deepcopy(self.contract)
        unsupported["rules"].append(
            {
                "kind": "timestamp",
                "path": "$[*].result.card.created_at",
                "replacement": "<forbidden-broad-normalization>",
                "value_rule": "RFC3339 UTC date-time ending in Z",
            }
        )
        with self.assertRaisesRegex(GoldenFixtureError, "unsupported dynamic"):
            normalize_dynamic(self.core.trace, unsupported)


if __name__ == "__main__":
    unittest.main()
