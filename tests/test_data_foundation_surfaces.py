import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.api import HapaLanguageRequestHandler, RequestError
from hapa_language.cli import main
from hapa_language.service import HapaLanguageService, ServiceError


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
        self.assertFalse(status["accepted_for_teaching"])
        catalog = self.service.data_foundation_catalog()
        self.assertEqual(catalog["wikidict"]["coverage"]["ordered_direction_count"], 30)
        self.assertFalse(
            catalog["independent_evidence"]["production_promotion_ready"]
        )
        routes = {(item["method"], item["path"]): item for item in self.service.routes()["routes"]}
        for route in (
            ("GET", "/v1/data-foundation/status"),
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

    def test_cli_core_parity_and_stable_limits(self):
        code, cli_status = self.invoke("data", "status")
        self.assertEqual(code, 0)
        self.assertEqual(cli_status, self.service.data_foundation_status())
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
