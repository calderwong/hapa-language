import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.events import canonical_json
from hapa_language.interchange import build_jsonld_bundle, import_jsonld_bundle


ROOT = Path(__file__).resolve().parent.parent


def load(path): return json.loads(path.read_text(encoding="utf-8"))


class InterchangeTests(unittest.TestCase):
    def bundle(self):
        return build_jsonld_bundle(bundle_id="hapa://hapa.language/bundle/fixture", generated_at="2026-07-14T00:00:00Z", cards=[load(ROOT / "data/cards/c01.json")], graphs=[load(ROOT / "data/graph/c01.json")], claim_sets=[load(ROOT / "data/claims/c01.json")], source_registry=load(ROOT / "data/source-registry.json"), provenance={"evidence_class": "verified_fixture"}, extensions={"example.org.unknown": {"kept": True}})

    def test_deterministic_round_trip_preserves_extensions(self):
        first = self.bundle(); second = self.bundle(); self.assertEqual(canonical_json(first), canonical_json(second))
        imported = import_jsonld_bundle(first); self.assertTrue(imported["extensions"]["example.org.unknown"]["kept"]); self.assertEqual(imported["cards"][0]["extensions"]["hapa.language.candidate-code"], "C01")

    def test_digest_tamper_is_rejected(self):
        bundle = self.bundle(); bundle["provenance"]["forged"] = True
        with self.assertRaisesRegex(ContractError, "jsonld_digest"): import_jsonld_bundle(bundle)

    def test_candidate_cannot_be_promoted_by_interchange(self):
        bundle = self.bundle(); card_node = next(node for node in bundle["@graph"] if node["@type"] == "hapa:card_manifest"); card_node["hapa:native"]["validation_facets"].append("accepted_for_teaching")
        unsigned = {key: value for key, value in bundle.items() if key != "content_digest"}
        from hapa_language.events import sha256_hex
        bundle["content_digest"] = sha256_hex(canonical_json(unsigned))
        with self.assertRaisesRegex(ContractError, "import_promotion|candidate_required"): import_jsonld_bundle(bundle)

    def test_jsonld_is_projection_not_mutation(self):
        card = load(ROOT / "data/cards/c01.json"); original = copy.deepcopy(card); build_jsonld_bundle(bundle_id="fixture", generated_at="2026-07-14T00:00:00Z", cards=[card], graphs=[load(ROOT / "data/graph/c01.json")], claim_sets=[load(ROOT / "data/claims/c01.json")], source_registry=load(ROOT / "data/source-registry.json"), provenance={}); self.assertEqual(card, original)


if __name__ == "__main__": unittest.main()
