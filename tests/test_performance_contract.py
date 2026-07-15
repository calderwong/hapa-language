import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from benchmarks.fixtures import (
    DEFAULT_FIXTURE_IDENTITIES,
    build_synthetic_catalog,
    event_fixture_digest,
    peer_fixture_digest,
    synthetic_peer_snapshot,
    synthetic_private_events,
)
from benchmarks.run_performance import (
    BUDGETS,
    DEFAULT_DATASET,
    measured_input_manifest,
    run,
)
from hapa_language.peer_snapshots import snapshot_analysis, validate_snapshot
from hapa_language.service import HapaLanguageService


ROOT = Path(__file__).resolve().parents[1]


class PerformanceFixtureContractTests(unittest.TestCase):
    def test_event_and_peer_fixtures_are_pinned_deterministic_and_truth_labeled(self):
        self.assertEqual(
            event_fixture_digest(3, projection_state_bytes=16),
            "91532b55980e8bbf239dd8566c53d7145aefa03d5997298094088fec1da63b27",
        )
        events = list(synthetic_private_events(3, projection_state_bytes=16))
        self.assertEqual([event["feed_sequence"] for event in events], [0, 1, 2])
        self.assertEqual(events[1]["previous_digest"], events[0]["digest"])
        self.assertTrue(
            all(event["privacy_class"] == "local_private" for event in events)
        )
        self.assertTrue(all(event["export_class"] == "never" for event in events))

        self.assertEqual(
            peer_fixture_digest(3, object_count=4),
            "f3ef9e25b1d8a196251607bf32b2ee39b2bd8837fe9c3b8b1dfd91796bf3a9cd",
        )
        snapshot = validate_snapshot(synthetic_peer_snapshot(3, object_count=4))
        self.assertEqual(snapshot_analysis(snapshot)["status"], "ready")
        self.assertEqual(
            {item["body"]["truth_status"] for item in snapshot["objects"]},
            {"synthetic_engineering_fixture"},
        )

    def test_closed_catalog_fixture_is_reproducible_loadable_and_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = build_synthetic_catalog(
                ROOT / "data", root / "first", card_count=12
            )
            second = build_synthetic_catalog(
                ROOT / "data", root / "second", card_count=12
            )
            self.assertEqual(first, second)
            self.assertEqual(
                first["content_digest"],
                "e01860a6f7e341c8f5499ab0a76a29902bb9aa02618048de470cb6f037e795e2",
            )
            service = HapaLanguageService(
                data_root=root / "first", state_root=root / "state"
            )
            listing = service.cards()
            self.assertEqual(listing["count"], 12)
            self.assertEqual(
                listing["truth_state"], "candidate_not_accepted_for_teaching"
            )
            with self.assertRaisesRegex(ValueError, "C01-C99"):
                build_synthetic_catalog(
                    ROOT / "data", root / "too-many", card_count=100
                )

    def test_default_budgets_cover_every_declared_prototype_scale_lane(self):
        self.assertEqual(DEFAULT_DATASET["catalog_cards"], 99)
        self.assertEqual(DEFAULT_DATASET["history_events"], 5000)
        self.assertEqual(DEFAULT_DATASET["peer_snapshots"], 100)
        self.assertEqual(DEFAULT_DATASET["browser_cards"], 1000)
        for prefix in (
            "startup.",
            "catalog.",
            "history.",
            "peer_snapshots.",
            "browser.",
        ):
            self.assertTrue(any(key.startswith(prefix) for key in BUDGETS), prefix)
        self.assertLessEqual(
            BUDGETS["history.storage_bytes"], 64 * 1024 * 1024
        )
        self.assertLessEqual(
            BUDGETS["peer_snapshots.storage_bytes"], 32 * 1024 * 1024
        )

    def test_default_fixture_identities_match_the_published_release_pins(self):
        with tempfile.TemporaryDirectory() as temporary:
            catalog = build_synthetic_catalog(
                ROOT / "data", Path(temporary) / "catalog", card_count=99
            )
        self.assertEqual(
            catalog["content_digest"], DEFAULT_FIXTURE_IDENTITIES["catalog_99"]
        )
        self.assertEqual(
            event_fixture_digest(5000, projection_state_bytes=512),
            DEFAULT_FIXTURE_IDENTITIES["private_events_5000_state_512"],
        )
        self.assertEqual(
            peer_fixture_digest(100, object_count=25),
            DEFAULT_FIXTURE_IDENTITIES["peer_snapshot_100_objects_25"],
        )

    def test_measured_input_manifest_closes_over_every_consumed_product_tree(self):
        first = measured_input_manifest(ROOT)
        second = measured_input_manifest(ROOT)
        self.assertEqual(first, second)
        self.assertEqual(first["entry_count"], len(first["entries"]))
        self.assertEqual(
            first["total_bytes"], sum(row["bytes"] for row in first["entries"])
        )
        paths = {row["path"] for row in first["entries"]}
        for required in (
            "benchmarks/fixtures.py",
            "benchmarks/browser_benchmark.mjs",
            "benchmarks/run_performance.py",
            "hapa_language/service.py",
            "hapa_language/domain/recommendations.py",
            "schemas/card-manifest.schema.json",
            "data/index.json",
            "data/cards/c01.json",
            "web/index.html",
            "web/styles.css",
            "web/app.js",
        ):
            self.assertIn(required, paths)
        self.assertFalse(any("__pycache__" in path for path in paths))
        self.assertFalse(any(path.endswith(".pyc") for path in paths))
        self.assertRegex(first["tree_digest"], r"^[0-9a-f]{64}$")

    def test_real_browser_model_and_render_function_preserve_their_order_contracts(self):
        result = subprocess.run(
            [
                "node",
                str(ROOT / "benchmarks" / "browser_benchmark.mjs"),
                "--cards",
                "50",
                "--model-iterations",
                "3",
                "--render-iterations",
                "3",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["model"]["ordering_correct"])
        self.assertTrue(payload["render"]["ordering_correct"])
        self.assertEqual(payload["render"]["rendered_card_count"], 50)
        self.assertIn("no style, layout, paint", payload["render"]["boundary"])
        self.assertEqual(payload["chrome"]["status"], "measured")
        self.assertTrue(payload["chrome"]["ok"])
        self.assertGreater(
            payload["chrome"]["layout_probe"]["grid_width_css_px"], 0
        )
        self.assertGreater(
            payload["chrome"]["layout_probe"]["grid_height_css_px"], 0
        )
        self.assertEqual(payload["chrome"]["render"]["rendered_card_count"], 50)


class PerformanceBudgetGateTests(unittest.TestCase):
    def test_quick_profile_stays_inside_same_release_budgets(self):
        report = run("quick")
        failed = [check for check in report["checks"] if not check["ok"]]
        self.assertTrue(report["ok"], failed)
        self.assertEqual(report["schema_version"], "hapa.language.performance-report.v1")
        self.assertFalse(report["claim_boundary"]["production_scale_claim"])
        self.assertFalse(report["claim_boundary"]["pedagogical_evidence"])
        self.assertEqual(report["results"]["history"]["events_checked"], 100)
        self.assertEqual(
            [step["name"] for step in report["steps_results"]],
            ["startup", "catalog", "history", "peer_snapshots", "browser"],
        )
        self.assertTrue(all(step["ok"] for step in report["steps_results"]))
        self.assertEqual(report["tasks"], [])
        self.assertEqual(report["downloads"], [])
        self.assertEqual(
            report["provenance"]["measured_input_tree_digest"],
            report["input_manifest"]["tree_digest"],
        )
        self.assertEqual(
            report["environment"]["measured_input_entry_count"],
            len(report["input_manifest"]["entries"]),
        )
        self.assertIn("cards_read", report["results"]["startup"]["external_probe_label"])


if __name__ == "__main__":
    unittest.main()
