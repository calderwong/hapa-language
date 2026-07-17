import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.api import HapaLanguageRequestHandler, RequestError
from hapa_language.cli import main
from hapa_language.service import HapaLanguageService, ServiceError
from tests.test_card_forge import content as forge_content
from tests.test_card_forge import value_score as forge_value_score


ROOT = Path(__file__).resolve().parents[1]


def opportunity(identifier="opportunity:en-it:surface-1"):
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": identifier,
        "source_language": "en",
        "target_language": "it",
        "source_lexical_sense_id": "sense:en:surface-1:v1",
        "target_realization": "free_paraphrase",
        "snapshot_ids": ["snapshot:wikidict:surface:v1"],
        "signal_ids": ["signal:surface:1"],
        "lexical_evidence_ids": ["evidence:lexical:1"],
        "usage_evidence_ids": ["evidence:usage:1"],
        "counterevidence_ids": [],
        "evidence_obligations": ["obligation:bilingual-review"],
        "method": "surface_fixture",
        "method_version": "surface-fixture-v1",
        "truth_status": "mapping_gap_candidate",
        "review_status": "bilingual_review_required",
        "evidence_sha256": hashlib.sha256(b"surface-evidence").hexdigest(),
        "lineage_sha256": hashlib.sha256(b"surface-lineage").hexdigest(),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {"x-fixture": True},
    }


def score_input(identifier="opportunity:en-it:surface-1"):
    components = {
        "functional_leverage": 5000,
        "compositional_leverage": 5000,
        "conceptual_divergence": 5000,
        "information_loss": 5000,
        "learner_confusion": 5000,
        "cultural_explanatory_value": 5000,
        "emotional_value": 5000,
        "cross_pair_reuse": 5000,
        "usage_dispersion": 5000,
        "domain_breadth": 5000,
        "evidence_quality": 5000,
        "novelty": 5000,
        "learner_relevance": 5000,
        "card_readiness": 5000,
        "register_currency": 5000,
        "uncertainty": 2000,
        "review_cost": 2000,
    }
    return {
        "opportunity_id": identifier,
        "source_language": "en",
        "target_language": "it",
        "domain": "general",
        "truth_status": "mapping_gap_candidate",
        "review_status": "bilingual_review_required",
        "calibration_status": "pair_uncalibrated",
        "scientific_confidence_basis_points": 5000,
        "components": components,
        "evidence_obligations": ["obligation:bilingual-review"],
        "blocking_counterevidence": False,
        "component_evidence_ids": {
            key: ["evidence:value:%s" % key] for key in components
        },
        "hard_gates": {
            "provenance_verified": True,
            "rights_cleared": True,
            "integrity_verified": True,
            "resource_complete": True,
            "duplicate_of": None,
            "superseded_by": None,
        },
    }


class DataFoundationSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.state
        )

    def tearDown(self):
        self.temporary.cleanup()

    def invoke(self, *arguments, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            ["--state-root", str(self.state), *arguments],
            stdin=io.StringIO(stdin),
            stdout=stdout,
            stderr=stderr,
        )
        rendered = stdout.getvalue() or stderr.getvalue()
        self.assertEqual(rendered.count("\n"), 1)
        return code, json.loads(rendered)

    def test_status_catalog_routes_and_redacted_jobs_are_truthful(self):
        status = self.service.data_foundation_status()
        self.assertEqual(
            status["schema_version"], "hapa.language.data-foundation-status.v1"
        )
        self.assertEqual(status["languages"], ["en", "it", "ja", "zh", "vi", "ko"])
        self.assertEqual(status["directed_pair_count"], 30)
        self.assertEqual(
            status["opportunity_science"]["production_status"], "resource_gap"
        )
        disk = status["disk"]
        self.assertEqual(disk["free_bytes"], disk["immediately_free_bytes"])
        self.assertGreater(disk["volume_total_bytes"], 0)
        self.assertGreater(disk["build_peak_bytes"], 0)
        self.assertGreater(disk["untouched_reserve_bytes"], 0)
        self.assertIn(
            disk["important_usage_measurement_status"],
            {
                "measured",
                "measurement_unavailable",
                "measurement_inconsistent_below_immediate_free",
                "provider_unavailable",
                "unsupported_platform",
            },
        )
        self.assertRegex(disk["capacity_receipt_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(disk["capacity_receipt_state"], "live")
        self.assertLess(disk["measured_at"], disk["expires_at"])
        self.assertNotIn("receipt_path", json.dumps(status))
        self.assertFalse(status["accepted_for_teaching"])
        hybrid = status["hybrid_projection"]
        self.assertEqual(
            hybrid["authority"]["canonical_store"], "hapa_language_sqlite"
        )
        self.assertEqual(hybrid["elasticsearch"]["status"], "not_built")
        self.assertFalse(hybrid["network_used"])
        self.assertFalse(hybrid["state_mutated"])
        self.assertFalse(hybrid["alias_activation_performed"])
        catalog = self.service.data_foundation_catalog()
        self.assertEqual(catalog["wikidict"]["coverage"]["ordered_direction_count"], 30)
        self.assertFalse(
            catalog["independent_evidence"]["production_promotion_ready"]
        )
        routes = {(item["method"], item["path"]): item for item in self.service.routes()["routes"]}
        for route in (
            ("GET", "/v1/data-foundation/status"),
            ("GET", "/v1/data-foundation/hybrid-projection"),
            ("GET", "/v1/data-foundation/current-refresh"),
            ("GET", "/v1/lexicon/search"),
            ("GET", "/v1/opportunities"),
            ("POST", "/v1/opportunities/discover"),
            ("POST", "/v1/opportunities/{id}/triage"),
            ("POST", "/v1/full-data-backup/create"),
        ):
            self.assertEqual(routes[route]["auth"], "protected")
        result = self.service.opportunity_discover(
            {"max_source_senses_per_language": 1, "offline": True}, "discover-one"
        )
        self.assertEqual(result["run"]["resource_gap_direction_count"], 30)
        jobs = self.service.data_foundation_jobs()
        self.assertEqual(jobs["count"], 1)
        self.assertNotIn("result", jobs["items"][0])
        self.assertNotIn("command", jobs["items"][0])

    def test_dry_run_discovery_and_backup_do_not_write_data_foundation_state(self):
        before = sorted(
            path.relative_to(self.state).as_posix()
            for path in self.state.rglob("*")
        )
        result = self.service.opportunity_discover(
            {
                "max_source_senses_per_language": 1,
                "offline": True,
                "dry_run": True,
            },
            None,
        )
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["run"]["direction_count"], 30)
        self.assertEqual(result["run"]["candidate_count"], 0)
        plan = self.service.full_data_backup_create(
            {
                "backup_id": "backup-plan-one",
                "offline": True,
                "dry_run": True,
            },
            None,
        )
        self.assertEqual(plan["status"], "validated_no_write")
        self.assertTrue(plan["destination_selected_by_service"])
        self.assertEqual(
            plan["logical_size_ceiling_bytes"], 256 * 1024 * 1024 * 1024
        )
        self.assertEqual(
            plan["absolute_supported_ceiling_bytes"],
            plan["logical_size_ceiling_bytes"],
        )
        self.assertEqual(
            plan["untouched_reserve_bytes"], 64 * 1024 * 1024 * 1024
        )
        self.assertFalse(plan["live_free_space_measured_at_execution"])
        self.assertFalse(plan["free_space_inferred_from_logical_size_ceiling"])
        after = sorted(
            path.relative_to(self.state).as_posix()
            for path in self.state.rglob("*")
        )
        self.assertEqual(before, after)
        self.assertFalse((self.root / "state-full-data-backups").exists())
        with self.assertRaisesRegex(ServiceError, "unsupported fields"):
            self.service.full_data_backup_create(
                {
                    "backup_id": "backup-plan-two",
                    "destination": "/tmp/caller-path",
                    "dry_run": True,
                },
                None,
            )

    def test_opportunity_paging_detail_rank_and_private_triage(self):
        for index in range(3):
            self.service.corpus_store.put_opportunity(
                opportunity("opportunity:en-it:surface-%d" % index)
            )
        first = self.service.opportunities(limit=2)
        self.assertEqual(first["count"], 2)
        self.assertIsNotNone(first["next_cursor"])
        second = self.service.opportunities(limit=2, cursor=first["next_cursor"])
        self.assertEqual(second["count"], 1)
        ids = [item["opportunity_id"] for item in first["items"] + second["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        detail = self.service.opportunity(ids[0])
        self.assertTrue(detail["states"]["partial"])
        self.assertTrue(detail["states"]["uncalibrated"])
        ranked = self.service.opportunity_rank(
            {"items": [score_input(ids[0])], "limit": 1, "offline": True, "dry_run": True}
        )
        self.assertEqual(ranked["ranking"]["input_count"], 1)
        self.assertFalse(ranked["accepted_for_teaching"])
        triage_command = {
            "expected_version": 0,
            "occurred_at": "2026-07-16T12:00:00Z",
            "actor_id": "curator:surface",
            "action": "needs_evidence",
            "reason_code": "reason:surface:needs-evidence",
            "evidence_ids": [],
            "dry_run": True,
        }
        planned = self.service.opportunity_triage(ids[0], triage_command, "triage-one")
        self.assertEqual(planned["status"], "validated_no_write")
        self.assertIsNone(self.service.opportunity(ids[0])["triage"])
        triage_command["dry_run"] = False
        stored = self.service.opportunity_triage(ids[0], triage_command, "triage-one")
        replay = self.service.opportunity_triage(ids[0], triage_command, "triage-one")
        self.assertEqual(stored["event_id"], replay["event_id"])
        self.assertTrue(replay["ledger_idempotent"])
        current = self.service.opportunity(ids[0])["triage"]
        self.assertEqual(current["privacy_class"], "local_private")
        self.assertEqual(current["export_class"], "never")

    def test_compact_ui_mark_and_draft_use_durable_exact_receipts(self):
        identifier = "opportunity:en-it:compact-card"
        candidate = opportunity(identifier)
        packet = forge_content()
        candidate.update(
            {
                "source_lexical_sense_id": "sense:en:fixture-1:v1",
                "target_realization": "free_paraphrase",
                "evidence_obligations": [],
                "truth_status": "reviewed_expression_opportunity",
                "review_status": "bilingual_reviewed_candidate",
                "extensions": {
                    "hapa.language.card-forge-content": packet,
                },
            }
        )
        self.service.corpus_store.put_opportunity(candidate)
        score = forge_value_score(candidate)
        ranked = self.service.opportunity_rank(
            {"items": [score], "limit": 1, "offline": True, "dry_run": False}
        )
        self.assertEqual(ranked["stored_score_count"], 1)
        code, cli_ranked = self.invoke(
            "opportunities",
            "rank",
            "--json",
            json.dumps({"items": [score]}),
            "--store",
        )
        self.assertEqual(code, 0)
        self.assertEqual(cli_ranked["stored_score_count"], 1)
        listed = self.service.opportunities(limit=5)
        self.assertEqual(listed["opportunities"][0]["score"]["score_sha256"], score["score_sha256"])
        code, cli_plan = self.invoke(
            "opportunities",
            "mark",
            identifier,
            "--actor-id",
            "actor:compact:curator",
            "--expected-version",
            "0",
            "--reason-code",
            "reason:compact:card-ready",
            "--evidence-id",
            "evidence:lexical:1",
            "--evidence-id",
            "evidence:usage:1",
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertTrue(cli_plan["dry_run"])
        command = {
            "actor_id": "actor:compact:curator",
            "expected_version": 0,
            "reason_code": "reason:compact:card-ready",
            "evidence_ids": ["evidence:lexical:1", "evidence:usage:1"],
            "dry_run": False,
        }
        marked = self.service.opportunity_mark(
            identifier, command, "compact-mark-one"
        )
        self.assertEqual(marked["status"], "candidate_marker_recorded")
        self.assertTrue(marked["marker_receipt"]["drafting_allowed"])
        self.assertFalse(marked["accepted_for_teaching"])
        marker_id = marked["marker_receipt"]["marker_id"]
        replay = self.service.opportunity_mark(
            identifier, command, "compact-mark-one"
        )
        self.assertEqual(replay["marker_receipt"], marked["marker_receipt"])
        detail = self.service.opportunity(identifier)
        self.assertEqual(detail["score"]["score_sha256"], score["score_sha256"])
        self.assertEqual(detail["current_decision"]["action"], "mark_card_candidate")
        self.assertEqual(detail["marker_receipt"]["marker_id"], marker_id)
        drafted = self.service.opportunity_draft(
            identifier,
            {
                "marker_receipt_id": marker_id,
                "content_inputs": {},
                "dry_run": False,
            },
            "compact-draft-one",
        )
        self.assertEqual(drafted["forge"]["status"], "proposal_ready")
        self.assertFalse(drafted["authoritative_card_created"])
        self.assertEqual(
            drafted["draft_receipt"]["draft_receipt_id"],
            drafted["forge"]["forge_id"],
        )
        code, cli_draft = self.invoke(
            "opportunities",
            "draft",
            identifier,
            "--marker-receipt-id",
            marker_id,
            "--content-inputs",
            "{}",
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertTrue(cli_draft["dry_run"])
        with self.assertRaisesRegex(ServiceError, "mark the exact packet again"):
            self.service.opportunity_draft(
                identifier,
                {
                    "marker_receipt_id": marker_id,
                    "content_inputs": {
                        "natural_target_explanation": "A changed explanation."
                    },
                    "dry_run": True,
                },
                None,
            )

    def test_cli_core_parity_and_stable_limits(self):
        code, hybrid = self.invoke("data", "hybrid", "status")
        self.assertEqual(code, 0)
        self.assertEqual(
            hybrid, self.service.data_foundation_hybrid_projection()
        )
        self.assertTrue(hybrid["read_only"])
        self.assertFalse(hybrid["network_used"])
        self.assertFalse(hybrid["state_mutated"])
        code, cli_status = self.invoke("data", "status")
        self.assertEqual(code, 0)
        service_status = self.service.data_foundation_status()
        for value in (cli_status, service_status):
            value.pop("status_sha256", None)
            for field in (
                "free_bytes",
                "immediately_free_bytes",
                "important_usage_available_bytes",
                "estimated_reclaimable_bytes",
                "available_for_start_gate_bytes",
                "shortfall_bytes",
                "measured_at",
                "expires_at",
                "capacity_receipt_sha256",
            ):
                value["disk"].pop(field, None)
            for field in (
                "observed_free_bytes",
                "immediately_free_bytes",
                "important_usage_available_bytes",
                "estimated_reclaimable_bytes",
                "available_for_start_gate_bytes",
                "shortfall_bytes",
                "measured_at",
                "expires_at",
                "capacity_receipt_sha256",
            ):
                value["corpus"]["current_snapshot"].pop(field, None)
        self.assertEqual(cli_status, service_status)
        code, listed = self.invoke("opportunities", "list", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertEqual(listed, self.service.opportunities(limit=5))
        code, planned = self.invoke(
            "data",
            "full-backup",
            "create",
            "--backup-id",
            "cli-backup-plan",
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertTrue(planned["dry_run"])
        code, error = self.invoke("data", "search", "a", "--language", "en", "--limit", "101")
        self.assertEqual(code, 1)
        self.assertEqual(error["error"]["code"], "invalid_limit")

    def test_hybrid_status_on_absent_state_is_a_pure_not_built_projection(self):
        absent = self.root / "absent-hybrid-state"
        stdout = io.StringIO()
        code = main(
            ["--state-root", str(absent), "data", "hybrid", "status"],
            stdin=io.StringIO(""),
            stdout=stdout,
            stderr=io.StringIO(),
        )
        self.assertEqual(code, 0)
        value = json.loads(stdout.getvalue())
        self.assertEqual(value["elasticsearch"]["status"], "not_built")
        self.assertFalse(value["network_used"])
        self.assertFalse(value["state_mutated"])
        self.assertFalse(absent.exists())

    def test_handler_query_parser_rejects_duplicates_and_unknown_fields(self):
        handler = object.__new__(HapaLanguageRequestHandler)
        handler.path = "/v1/lexicon/search?q=a&language=en&limit=5"
        self.assertEqual(
            handler._query_parameters(("q", "language", "limit"))["q"], "a"
        )
        handler.path = "/v1/lexicon/search?q=a&q=b"
        with self.assertRaisesRegex(RequestError, "duplicate"):
            handler._query_parameters(("q",))
        handler.path = "/v1/lexicon/search?q=a&url=https%3A%2F%2Fexample.test"
        with self.assertRaisesRegex(RequestError, "unsupported"):
            handler._query_parameters(("q",))

    def test_job_storage_refuses_symlink_ancestor_without_writing_target(self):
        target = self.root / "outside"
        target.mkdir()
        (self.state / "data-foundation").symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ServiceError, "unsafe"):
            self.service.data_foundation_jobs()
        self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
