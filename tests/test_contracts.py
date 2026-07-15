import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError, identity_fixture, make_global_id, parse_global_id, validate_external_mapping, validate_identity


class ContractTests(unittest.TestCase):
    UUID = "00000000-0000-4000-8000-000000000001"

    def test_stable_identity_is_opaque_reversible_and_versioned(self):
        value = identity_fixture("concept_hypothesis", self.UUID, "2.1.0-beta.1")
        value["extensions"] = {"org.hapa.future": {"unknown": [1, True, None]}}
        normalized = validate_identity(value)
        self.assertEqual(parse_global_id(normalized["global_id"]), {"entity_kind": "concept_hypothesis", "native_id": self.UUID})
        self.assertEqual(normalized["extensions"], value["extensions"])
        self.assertIsNot(normalized["extensions"], value["extensions"])

    def test_identity_rejects_label_derived_or_mismatched_ids(self):
        value = identity_fixture("claim", self.UUID)
        value["global_id"] = make_global_id("card_manifest", self.UUID)
        with self.assertRaisesRegex(ContractError, "identity_mismatch"):
            validate_identity(value)

    def test_ancestry_cannot_point_to_same_version(self):
        value = identity_fixture("claim", self.UUID)
        value["ancestry"]["parents"] = [{"global_id": value["global_id"], "version": value["version"]}]
        with self.assertRaisesRegex(ContractError, "ancestry_cycle"):
            validate_identity(value)

    def test_external_mapping_taxonomy_preserves_non_equivalence(self):
        base = {"system": "example.org", "external_id": "sense/4", "mapping_type": "untranslatable", "evidence_ids": ["ev-1"], "scope": {"language": "it"}, "extensions": {}}
        self.assertEqual(validate_external_mapping(base)["mapping_type"], "untranslatable")
        bad = copy.deepcopy(base); bad["mapping_type"] = "same_as"
        with self.assertRaisesRegex(ContractError, "mapping_type"):
            validate_external_mapping(bad)

    def test_all_foundation_schemas_are_json_schema_documents(self):
        root = Path(__file__).resolve().parents[1] / "schemas"
        for name in ("identity.schema.json", "meaning-graph.schema.json", "claim.schema.json", "card-manifest.schema.json", "construction.schema.json"):
            value = json.loads((root / name).read_text())
            self.assertEqual(value["$schema"], "https://json-schema.org/draft/2020-12/schema")


if __name__ == "__main__":
    unittest.main()
