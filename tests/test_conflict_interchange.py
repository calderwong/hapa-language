import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain.conflicts import (
    create_lineage_action,
    create_lineage_receipt,
    project_artifact_conflicts,
)
from hapa_language.events import canonical_json, sha256_hex
from hapa_language.interchange import build_jsonld_bundle, import_jsonld_bundle


ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


class ConflictInterchangeTests(unittest.TestCase):
    def setUp(self):
        fixture = load("tests/fixtures/conflicts/artifact-refs.json")
        self.root = fixture["refs"]["root"]
        self.branch = fixture["refs"]["branch_a"]
        self.key = "fixture:interchange-origin"
        action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:interchange-fork",
            action="fork",
            actor_ref={"actor_id": "actor:interchange", "key_id": self.key},
            card_id="C01",
            card_version="1.0.0",
            inputs=[self.root],
            result=self.branch,
            expected_heads=[self.root],
            occurred_at="2026-07-15T00:00:00Z",
        )
        self.receipt = create_lineage_receipt(action, origin_key=self.key)
        self.projection = project_artifact_conflicts(
            [self.receipt], available_artifacts=[self.root]
        )
        self.kwargs = {
            "bundle_id": "urn:hapa:language:bundle:conflict-interchange",
            "generated_at": "2026-07-15T00:00:00Z",
            "cards": [load("data/cards/c01.json")],
            "graphs": [load("data/graph/c01.json")],
            "claim_sets": [load("data/claims/c01.json")],
            "source_registry": load("data/source-registry.json"),
            "provenance": {"truth_state": "receipt_projection_not_consensus"},
        }

    def test_optional_lineage_nodes_round_trip_without_changing_legacy_default(self):
        legacy = build_jsonld_bundle(**self.kwargs)
        explicit_empty = build_jsonld_bundle(
            **self.kwargs, lineage_receipts=[], conflict_projections=[]
        )
        self.assertEqual(canonical_json(legacy), canonical_json(explicit_empty))

        bundle = build_jsonld_bundle(
            **self.kwargs,
            lineage_receipts=[self.receipt],
            conflict_projections=[self.projection],
        )
        node_types = {node["@type"] for node in bundle["@graph"]}
        self.assertIn("hapa:artifact_lineage_receipt", node_types)
        self.assertIn("hapa:artifact_conflict_projection", node_types)
        imported = import_jsonld_bundle(bundle)
        self.assertEqual(imported["lineage_receipts"], [self.receipt])
        self.assertEqual(imported["conflict_projections"], [self.projection])

    def test_lineage_native_identity_and_digest_tamper_are_rejected(self):
        bundle = build_jsonld_bundle(
            **self.kwargs,
            lineage_receipts=[self.receipt],
            conflict_projections=[self.projection],
        )
        tampered = copy.deepcopy(bundle)
        node = next(
            item
            for item in tampered["@graph"]
            if item["@type"] == "hapa:artifact_lineage_receipt"
        )
        node["@id"] += ":forged"
        tampered["content_digest"] = sha256_hex(
            canonical_json(
                {key: value for key, value in tampered.items() if key != "content_digest"}
            )
        )
        with self.assertRaisesRegex(ContractError, "identity_mismatch"):
            import_jsonld_bundle(tampered)

    def test_quarantined_projection_is_not_portable_without_exact_source_basis(self):
        invalid = copy.deepcopy(self.receipt)
        invalid["unexpected_private_body"] = "must never be embedded"
        quarantined = project_artifact_conflicts([invalid])

        with self.assertRaisesRegex(ContractError, "quarantine_basis_required"):
            build_jsonld_bundle(
                **self.kwargs,
                conflict_projections=[quarantined],
            )

        forged_portable = build_jsonld_bundle(**self.kwargs)
        forged_portable["@graph"].append(
            {
                "@id": quarantined["projection_id"],
                "@type": "hapa:artifact_conflict_projection",
                "hapa:native": quarantined,
            }
        )
        forged_portable["@graph"].sort(key=lambda node: node["@id"])
        forged_portable["content_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in forged_portable.items()
                    if key != "content_digest"
                }
            )
        )
        with self.assertRaisesRegex(ContractError, "quarantine_basis_required"):
            import_jsonld_bundle(forged_portable)


if __name__ == "__main__":
    unittest.main()
