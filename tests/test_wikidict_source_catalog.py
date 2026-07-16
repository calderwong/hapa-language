import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.wikidict_catalog import (
    CORE_LANGUAGES,
    PINNED_ARTIFACT_BLOB_OIDS,
    PINNED_REPOSITORY_EVIDENCE,
    project_wikidict_coverage,
    validate_wikidict_source_catalog,
    validate_wikidict_tree_enumeration,
)


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "wikidict" / "source-catalog.json"
TREE_FIXTURE_PATH = ROOT / "tests" / "fixtures" / "wikidict" / "pinned-tree-entries.json"
COVERAGE_FIXTURE_PATH = (
    ROOT / "tests" / "fixtures" / "wikidict" / "six-language-catalog-coverage.json"
)
SCHEMA_PATH = ROOT / "schemas" / "wikidict-source-catalog.schema.json"


class WikiDictSourceCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        cls.tree_fixture = json.loads(TREE_FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.coverage_fixture = json.loads(COVERAGE_FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    def test_catalog_validates_without_mutation_and_uses_exact_pins(self):
        before = copy.deepcopy(self.catalog)
        normalized = validate_wikidict_source_catalog(self.catalog)
        self.assertEqual(self.catalog, before)
        self.assertEqual(normalized, before)
        self.assertIsNot(normalized, self.catalog)

        repositories = {row["repository_id"]: row for row in normalized["repositories"]}
        self.assertEqual(set(repositories), set(PINNED_REPOSITORY_EVIDENCE))
        for repository_id, evidence in PINNED_REPOSITORY_EVIDENCE.items():
            with self.subTest(repository=repository_id):
                row = repositories[repository_id]
                self.assertEqual(row["commit_oid"], evidence["commit_oid"])
                self.assertEqual(row["tree_oid"], evidence["tree_oid"])
                self.assertEqual(row["role"], evidence["role"])
                self.assertEqual(row["license"]["git_blob_oid"], evidence["license_blob_oid"])
                self.assertEqual(len(row["commit_oid"]), 40)
                self.assertEqual(len(row["tree_oid"]), 40)

    def test_fork_upstream_roles_and_missing_target_repositories_are_explicit(self):
        repositories = {row["repository_id"]: row for row in self.catalog["repositories"]}
        self.assertEqual(repositories["wikidict-it"]["role"], "declared_fork")
        self.assertEqual(repositories["wikidict-zh"]["role"], "declared_fork")
        self.assertEqual(repositories["wikidict-en"]["role"], "upstream")
        self.assertEqual(repositories["wikidict-ja"]["role"], "upstream")
        self.assertEqual(
            [gap["target_language"] for gap in self.catalog["target_repository_gaps"]],
            ["vi", "ko"],
        )
        for gap in self.catalog["target_repository_gaps"]:
            self.assertIsNone(gap["repository_url"])
            self.assertIsNone(gap["commit_oid"])
            self.assertIsNone(gap["tree_oid"])
            self.assertIn("do_not_invent", gap["reason"])

    def test_exact_recursive_tree_fixture_closes_every_selected_blob(self):
        before = copy.deepcopy(self.tree_fixture)
        normalized = validate_wikidict_tree_enumeration(self.catalog, self.tree_fixture)
        self.assertEqual(self.tree_fixture, before)
        self.assertEqual(normalized, before)
        self.assertEqual(
            [row["repository_id"] for row in normalized["repositories"]],
            ["wikidict-it", "wikidict-en", "wikidict-ja", "wikidict-zh", "wikidict-wordlist"],
        )
        for row in normalized["repositories"]:
            with self.subTest(repository=row["repository_id"]):
                expected = PINNED_REPOSITORY_EVIDENCE[row["repository_id"]]
                self.assertEqual(len(row["entries"]), expected["tree_entry_count"])
                by_path = {entry["git_path"]: entry for entry in row["entries"]}
                self.assertEqual(by_path["LICENSE"]["git_blob_oid"], expected["license_blob_oid"])
                self.assertEqual(by_path["README.md"]["git_blob_oid"], expected["readme_blob_oid"])
                self.assertNotIn("sha256", by_path["LICENSE"])

    def test_six_language_projection_is_exactly_thirty_ordered_directions(self):
        projected = project_wikidict_coverage(self.catalog)
        self.assertEqual(projected, self.catalog["coverage"])
        self.assertEqual(projected, self.coverage_fixture["coverage"])
        self.assertEqual(projected["ordered_direction_count"], 30)
        self.assertEqual(projected["available_direction_count"], 20)
        self.assertEqual(projected["unavailable_direction_count"], 10)

        pairs = {
            (row["source_language"], row["target_language"]): row
            for row in projected["directions"]
        }
        expected_pairs = {
            (source, target)
            for source in CORE_LANGUAGES
            for target in CORE_LANGUAGES
            if source != target
        }
        self.assertEqual(set(pairs), expected_pairs)
        self.assertEqual(pairs[("vi", "ko")]["status"], "target_repository_unavailable")
        self.assertEqual(pairs[("ko", "vi")]["status"], "target_repository_unavailable")
        self.assertIsNone(pairs[("vi", "ko")]["artifact_id"])
        self.assertEqual(
            {row["language"] for row in projected["wordlists"]},
            set(CORE_LANGUAGES),
        )
        english = next(row for row in projected["wordlists"] if row["language"] == "en")
        self.assertEqual(
            english["artifact_ids"],
            ["artifact:wikidict:wordlist:en:00", "artifact:wikidict:wordlist:en:01"],
        )

    def test_catalog_truth_and_staleness_are_non_promoting(self):
        self.assertEqual(
            self.catalog["generated_from"]["truth_boundary"],
            "interwiki_title_alignment_not_lexical_equivalence",
        )
        self.assertEqual(
            self.catalog["coverage"]["coverage_truth"],
            "missing_artifact_is_not_lexical_absence",
        )
        self.assertIsNone(self.catalog["staleness"]["extraction_date"])
        self.assertEqual(self.catalog["staleness"]["extraction_date_status"], "unknown")
        self.assertTrue(self.catalog["staleness"]["current_refresh_required"])
        self.assertEqual(
            {row["semantic_status"] for row in self.catalog["artifacts"]},
            {"interwiki_title_alignment_only", "monolingual_title_membership_only"},
        )

    def test_catalog_rejects_ref_path_license_gap_and_projection_drift(self):
        mutations = []

        value = copy.deepcopy(self.catalog)
        value["repositories"][0]["commit_oid"] = "0" * 40
        mutations.append((value, "const"))

        value = copy.deepcopy(self.catalog)
        value["repositories"][0]["license"]["git_blob_oid"] = "1" * 40
        mutations.append((value, "const"))

        value = copy.deepcopy(self.catalog)
        value["artifacts"][0]["git_path"] = "data/invented-from-readme.txt"
        mutations.append((value, "const"))

        value = copy.deepcopy(self.catalog)
        value["target_repository_gaps"][0]["repository_url"] = "https://github.com/example/invented"
        mutations.append((value, "const"))

        value = copy.deepcopy(self.catalog)
        value["coverage"]["available_direction_count"] = 21
        mutations.append((value, "coverage_projection"))

        value = copy.deepcopy(self.catalog)
        value["artifacts"] = value["artifacts"][:-1]
        mutations.append((value, "artifact_inventory"))

        for mutated, error_code in mutations:
            with self.subTest(error_code=error_code):
                with self.assertRaises(ContractError) as caught:
                    validate_wikidict_source_catalog(mutated)
                self.assertEqual(caught.exception.code, error_code)

    def test_tree_fixture_rejects_incomplete_or_mismatched_enumeration(self):
        missing = copy.deepcopy(self.tree_fixture)
        missing["repositories"][0]["entries"].pop()
        with self.assertRaises(ContractError) as caught:
            validate_wikidict_tree_enumeration(self.catalog, missing)
        self.assertEqual(caught.exception.code, "tree_inventory")

        wrong_blob = copy.deepcopy(self.tree_fixture)
        selected_path = self.catalog["artifacts"][0]["git_path"]
        entry = next(
            item
            for item in wrong_blob["repositories"][0]["entries"]
            if item["git_path"] == selected_path
        )
        entry["git_blob_oid"] = "2" * 40
        with self.assertRaises(ContractError) as caught:
            validate_wikidict_tree_enumeration(self.catalog, wrong_blob)
        self.assertEqual(caught.exception.code, "tree_object_oid")

        unselected = copy.deepcopy(self.tree_fixture)
        entry = next(
            item
            for item in unselected["repositories"][0]["entries"]
            if item["git_path"] == "data/af-it_wiki.txt"
        )
        entry["git_blob_oid"] = "f" * 40
        with self.assertRaises(ContractError) as caught:
            validate_wikidict_tree_enumeration(self.catalog, unselected)
        self.assertEqual(caught.exception.code, "tree_object_oid")

    def test_schema_is_closed_and_distinguishes_git_oids_from_sha256(self):
        self.assertEqual(
            self.schema["$schema"],
            "https://json-schema.org/draft/2020-12/schema",
        )
        self.assertFalse(self.schema["additionalProperties"])
        self.assertEqual(self.schema["properties"]["artifacts"]["minItems"], 27)
        self.assertEqual(self.schema["properties"]["artifacts"]["maxItems"], 27)
        self.assertFalse(self.schema["x-hapa-custody"]["git_blob_oids_are_sha256"])
        self.assertEqual(len(PINNED_ARTIFACT_BLOB_OIDS), 27)


if __name__ == "__main__":
    unittest.main()
