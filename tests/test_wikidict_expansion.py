import copy
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import canonical_json
from hapa_language.wikidict_expansion import (
    EXPANSION_CATALOG_SCHEMA,
    ExpansionPlanner,
    WikidictExpansionError,
)
from hapa_language.wikidict_slices import (
    ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
    COVERAGE_TRUTH,
    TRUTH_BOUNDARY,
    validate_slice_registry,
)
from tests.test_wikidict_slices import digest_json, fake_oid, synthetic_registry


def expansion_fixture(base):
    repo = {
        "repository_id": "repo-fr",
        "commit_oid": fake_oid("repo-fr:commit"),
        "tree_oid": fake_oid("repo-fr:tree"),
        "target_language": "fr",
        "license_source_path": "repo-fr/LICENSE",
        "license_git_blob_oid": fake_oid("repo-fr:license"),
        "readme_source_path": "repo-fr/README.md",
        "readme_git_blob_oid": fake_oid("repo-fr:readme"),
        "metadata": {"fixture": True},
    }
    artifacts = [
        {
            "artifact_id": "artifact:wordlist:fr",
            "repository_id": "repo-fr",
            "source_path": "repo-fr/data/fr-wordlist.txt",
            "expected_git_blob_oid": fake_oid("fr-wordlist"),
            "artifact_kind": "monolingual_title_wordlist",
            "row_format": "wordlist",
            "source_language": None,
            "target_language": None,
            "language": "fr",
            "segment": None,
            "semantic_status": "monolingual_title_membership_only",
            "owner_language": "fr",
        },
        {
            "artifact_id": "artifact:pair:ja-fr",
            "repository_id": "repo-fr",
            "source_path": "repo-fr/data/ja-fr.txt",
            "expected_git_blob_oid": fake_oid("ja-fr"),
            "artifact_kind": "directed_title_alignment",
            "row_format": "pair_tsv",
            "source_language": "ja",
            "target_language": "fr",
            "language": None,
            "segment": None,
            "semantic_status": "interwiki_title_alignment_only",
            "owner_language": "fr",
        },
        {
            "artifact_id": "artifact:pair:fr-ja",
            "repository_id": "repo-ja",
            "source_path": "repo-ja/data/fr-ja.txt",
            "expected_git_blob_oid": fake_oid("fr-ja"),
            "artifact_kind": "directed_title_alignment",
            "row_format": "pair_tsv",
            "source_language": "fr",
            "target_language": "ja",
            "language": None,
            "segment": None,
            "semantic_status": "interwiki_title_alignment_only",
            "owner_language": "ja",
        },
    ]
    directions = []
    for source, target in (("ja", "fr"), ("fr", "ja"), ("zh", "fr"), ("fr", "zh")):
        available = (source, target) in {("ja", "fr"), ("fr", "ja")}
        directions.append(
            {
                "source_language": source,
                "target_language": target,
                "availability_status": (
                    "available" if available else ARTIFACT_UNAVAILABLE_IN_PINNED_TREE
                ),
                "artifact_id": "artifact:pair:%s-%s" % (source, target) if available else None,
                "debt_code": None if available else ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
            }
        )
    budgets = {
        "fetch_bytes": 100,
        "staging_bytes": 200,
        "index_bytes": 300,
        "backup_bytes": 400,
        "fetch_seconds": 10,
        "import_seconds": 20,
        "query_seconds": 5,
        "diff_seconds": 5,
        "backup_seconds": 10,
        "pair_directions": 2,
    }
    limits = {"max_" + key: value * 10 for key, value in budgets.items()}
    limits["minimum_reserve_bytes"] = 1000
    return {
        "schema_version": EXPANSION_CATALOG_SCHEMA,
        "catalog_id": "catalog:wikidict-expansion:no-english-pivot",
        "version": "1",
        "observed_at": "2026-07-16T00:00:00Z",
        "base_registry_sha256": digest_json(validate_slice_registry(base)),
        "truth_boundary": TRUTH_BOUNDARY,
        "coverage_truth": COVERAGE_TRUTH,
        "limits": limits,
        "candidates": [
            {
                "language": "fr",
                "source": {
                    "status": "available",
                    "source_id": "fixture:wikidict-fr",
                    "repository_url": "https://example.invalid/wikidict-fr",
                    "exact_revision_pinned": True,
                },
                "rights": {
                    "status": "exact_pinned",
                    "license_identifier": "CC0-1.0",
                    "evidence_reference": "repo-fr/LICENSE",
                },
                "freshness": {
                    "status": "current",
                    "observed_at": "2026-07-16T00:00:00Z",
                    "reason": "bounded_fixture",
                },
                "budgets": budgets,
                "repositories": [repo],
                "artifacts": artifacts,
                "directions": directions,
                "notes": ["fixture route has no English pivot"],
            }
        ],
    }


class WikidictExpansionTests(unittest.TestCase):
    def test_extra_language_route_is_catalog_only_and_no_english_pivot(self):
        base = validate_slice_registry(synthetic_registry(("ja", "zh")))
        catalog = expansion_fixture(base)
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            planner = ExpansionPlanner(base, catalog, state_root=state)
            plan = planner.plan(["fr"], free_bytes=10_000)
            self.assertTrue(plan["catalog_only"])
            self.assertFalse(plan["english_pivot_required"])
            self.assertFalse(plan["activation_performed"])
            self.assertNotIn("en", base["languages"])
            self.assertEqual(plan["routes"][0]["route_state"], "ready_for_fetch")
            self.assertEqual(
                [task["stage"] for task in plan["routes"][0]["tasks"]],
                ["plan", "fetch", "import", "seal", "query", "diff", "backup", "promotion"],
            )
            self.assertEqual(plan["routes"][0]["tasks"][-1]["status"], "prohibited")
            receipt_path = state / "receipts" / "diff" / (
                "expansion-" + plan["receipt_sha256"] + ".json"
            )
            self.assertTrue(receipt_path.is_file())

            oracle = {
                "oracle_id": "oracle:measured-ja-zh-fr",
                "physical_data_file_count": 7,
                "total_byte_length": 7,
                "total_physical_rows": 7,
                "pair_file_count": 4,
                "pair_physical_rows": 4,
                "wordlist_file_count": 3,
                "wordlist_physical_rows": 3,
                "duplicate_rows": 0,
                "conflict_rows": 0,
                "maximum_raw_row_payload_bytes": 1,
                "unterminated_rows": 0,
                "owner_physical_rows": [
                    {"language": "ja", "physical_rows": 3},
                    {"language": "zh", "physical_rows": 2},
                    {"language": "fr", "physical_rows": 2},
                ],
            }
            materialized = planner.materialize_registry(plan, oracle)
            self.assertEqual(materialized["registry"]["languages"], ["ja", "zh", "fr"])
            self.assertTrue(materialized["receipt"]["measured_acceptance_oracle"])
            self.assertFalse(materialized["receipt"]["production_current_claimed"])
            validate_slice_registry(materialized["registry"])

    def test_typed_debt_states_block_materialization_without_invention(self):
        base = validate_slice_registry(synthetic_registry(("ja", "zh")))
        catalog = expansion_fixture(base)
        denied = copy.deepcopy(catalog)
        denied["candidates"][0]["rights"]["status"] = "unverified"
        planner = ExpansionPlanner(base, denied)
        plan = planner.plan(["fr"])
        self.assertEqual(plan["routes"][0]["route_state"], "rights_unverified")
        self.assertFalse(plan["routes"][0]["registry_materialization_allowed"])
        unknown = planner.plan(["de"])
        self.assertEqual(unknown["routes"][0]["route_state"], "unsupported_language")
        with self.assertRaises(WikidictExpansionError) as rejected:
            planner.materialize_registry(plan, {})
        self.assertEqual(rejected.exception.code, "expansion_route_blocked")

        constrained = ExpansionPlanner(base, catalog).plan(["fr"], free_bytes=1)
        self.assertEqual(constrained["routes"][0]["route_state"], "capacity_blocked")


if __name__ == "__main__":
    unittest.main()
