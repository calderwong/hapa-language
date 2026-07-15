import json
import unittest
from pathlib import Path

from hapa_language.domain import validate_card_manifest, validate_claim, validate_meaning_graph


ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ContentTests(unittest.TestCase):
    def test_exactly_ten_runtime_manifests_are_valid_candidates(self):
        paths = sorted((DATA / "cards").glob("*.json"))
        self.assertEqual(len(paths), 10)
        codes = []
        for path in paths:
            card = validate_card_manifest(load(path))
            codes.append(card["extensions"]["hapa.language.candidate-code"])
            self.assertIn("candidate", card["validation_facets"])
            self.assertIn("inference", card["validation_facets"])
            self.assertNotIn("accepted_for_teaching", card["validation_facets"])
            self.assertEqual(card["learner_data_policy"]["default_privacy"], "private_local")
            self.assertFalse(card["learner_data_policy"]["raw_attempt_exportable"])
            self.assertEqual(card["sync"]["state"], "local-unacknowledged")
            self.assertTrue(card["identity"]["global_id"].startswith("hapa://hapa.language/card_manifest/"))
            self.assertEqual(card["quality"]["derived"]["method"], "evidence-derived-v1")
        self.assertEqual(codes, ["C%02d" % number for number in range(1, 11)])

    def test_graphs_and_claims_are_independently_addressed_and_valid(self):
        for code in ("c%02d" % number for number in range(1, 11)):
            graph = validate_meaning_graph(load(DATA / "graph" / (code + ".json")))
            ids = [item["identity"]["global_id"] for item in graph["objects"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertTrue(any(item["kind"] == "semantic_residual" for item in graph["objects"]))
            claim_set = load(DATA / "claims" / (code + ".json"))
            self.assertTrue(claim_set["claims"])
            for raw in claim_set["claims"]:
                claim = validate_claim(raw)
                self.assertEqual([facet["facet"] for facet in claim["validation_facets"]], ["candidate"])
                self.assertEqual(claim["origin_kind"], "research_proposal")

    def test_every_source_reference_resolves_and_rights_are_explicit(self):
        registry = load(DATA / "source-registry.json")
        sources = {item["identity"]["global_id"]: item for item in registry["sources"]}
        self.assertEqual(len(sources), 23)
        for source in sources.values():
            self.assertTrue(source["url"].startswith(("http://", "https://")))
            self.assertTrue(source["license"])
            self.assertTrue(source["permitted_use"])
            self.assertTrue(source["risk"])
        for path in (DATA / "cards").glob("*.json"):
            card = load(path)
            self.assertTrue(card["graph_refs"]["source"])
            self.assertTrue(set(card["graph_refs"]["source"]).issubset(sources))

    def test_high_risk_cards_keep_their_degraded_guardrails(self):
        c08 = load(DATA / "research" / "cards" / "C08-it-mano-a-borsa.json")
        c09 = load(DATA / "research" / "cards" / "C09-it-ja-casino-stress-loan.json")
        c10 = load(DATA / "research" / "cards" / "C10-it-regional-now.json")
        self.assertFalse(c08["truth_state"]["accepted_for_teaching"])
        self.assertIn("missing", c08["gaps"]["licensed_audio_video"])
        self.assertIn("missing", c09["gaps"]["licensed_audio_video"])
        self.assertIn("missing", c10["gaps"]["native_community_review"])
        for draft in (c08, c09, c10):
            rendered = json.dumps(draft, ensure_ascii=False).lower()
            self.assertNotIn("verbatim_example", rendered)
            self.assertNotIn("source_quote", rendered)

    def test_no_media_is_smuggled_into_the_candidate_pack(self):
        media_suffixes = {".wav", ".mp3", ".m4a", ".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png"}
        self.assertEqual([path for path in DATA.rglob("*") if path.suffix.lower() in media_suffixes], [])


if __name__ == "__main__":
    unittest.main()
