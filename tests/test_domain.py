import copy
import unittest

from hapa_language.contracts import ContractError, identity_fixture
from hapa_language.domain import CARD_TYPES, derive_quality, validate_card_manifest, validate_claim, validate_construction, validate_curated_view, validate_meaning_graph, validate_parse_result


def ident(kind, number):
    return identity_fixture(kind, f"00000000-0000-4000-8000-{number:012d}")


def scope():
    return {"languages": ["ja", "it"], "regions": [], "communities": ["fixture-only"], "age_groups": [], "registers": ["neutral"], "interaction_contexts": ["fixture"], "media": ["text"], "time": {"as_of": "2026-07-14"}}


class DomainTests(unittest.TestCase):
    def graph(self):
        objects = []
        for kind, language, number in (("concept_hypothesis", "ja", 2), ("lexical_sense", "it", 3), ("semantic_residual", None, 4), ("representation", None, 5)):
            objects.append({"identity": ident(kind, number), "kind": kind, "labels": [{"language": language or "und", "text": f"fixture-{number}"}], "language": language, "scope": {"community": "fixture-only"}, "representation_method": "narrative" if kind == "representation" else None, "external_mappings": [], "extensions": {}})
        return {"identity": ident("meaning_graph", 1), "objects": objects, "links": [{"identity": ident("meaning_link", 6), "from_id": objects[0]["identity"]["global_id"], "relation": "overlaps_without_pivot", "to_id": objects[1]["identity"]["global_id"], "residual_ids": [objects[2]["identity"]["global_id"]], "extensions": {}}], "extensions": {}}

    def test_plural_graph_links_languages_directly_and_residual_is_first_class(self):
        result = validate_meaning_graph(self.graph())
        self.assertEqual({o["language"] for o in result["objects"] if o["language"]}, {"ja", "it"})
        self.assertEqual(result["objects"][2]["kind"], "semantic_residual")
        self.assertNotIn("pivot_language", result)

    def test_pivot_and_embedded_unknown_core_fields_are_rejected(self):
        value = self.graph(); value["pivot_language"] = "en"
        with self.assertRaisesRegex(ContractError, "unknown_field"):
            validate_meaning_graph(value)
        value = self.graph(); value["objects"][1]["identity"] = copy.deepcopy(value["objects"][0]["identity"]); value["objects"][1]["kind"] = "concept_hypothesis"
        with self.assertRaisesRegex(ContractError, "duplicate_id"):
            validate_meaning_graph(value)

    def claim(self):
        return {"identity": ident("claim", 10), "subject_id": ident("concept_hypothesis", 2)["global_id"], "relation": "may_overlap", "object": {"kind": "entity", "id": ident("lexical_sense", 3)["global_id"]}, "scope": scope(), "author": {"actor_id": "actor-proposer", "roles": ["learner"]}, "evidence": ["evidence-1"], "confidence": {"value": 0.4, "basis": "fixture", "uncertainty": "community review missing"}, "validation_facets": [{"facet": "candidate", "actor_id": "actor-proposer", "authority_role": "proposer", "event_id": "event-candidate", "evidence_ids": ["evidence-1"], "scope": scope()}, {"facet": "disputed", "actor_id": "actor-reviewer", "authority_role": "community_reviewer", "event_id": "event-dispute", "evidence_ids": ["evidence-2"], "scope": scope()}], "competes_with": [ident("claim", 11)["global_id"]], "supersedes": [], "retracts": [], "origin_kind": "learner_proposal", "extensions": {}}

    def test_claim_facets_coexist_and_curated_view_keeps_dissent(self):
        result = validate_claim(self.claim())
        self.assertEqual({f["facet"] for f in result["validation_facets"]}, {"candidate", "disputed"})
        cid = result["identity"]["global_id"]
        view = {"identity": ident("curated_view", 12), "labels": [{"language": "it", "text": "fixture"}], "scope": scope(), "included_claim_ids": [cid], "dissent_claim_ids": [cid], "excluded_claims": [], "curator": {"actor_id": "curator"}, "review_decision_id": "decision-1", "status": "published", "extensions": {}}
        self.assertEqual(validate_curated_view(view)["dissent_claim_ids"], [cid])

    def test_proposal_cannot_self_promote(self):
        value = self.claim(); value["validation_facets"].append({"facet": "accepted_for_teaching", "actor_id": "actor-proposer", "authority_role": "teaching_curator", "event_id": "event-bad", "evidence_ids": ["evidence-1"], "scope": scope()})
        with self.assertRaisesRegex(ContractError, "self_promotion"):
            validate_claim(value)

    def card(self, card_type="contrast"):
        observations = [{"dimension": "completeness", "value": 1.0, "event_ids": ["event-complete"], "reversible": True}, {"dimension": "evidence", "value": 0.6, "event_ids": ["event-source"], "reversible": True}]
        return {"identity": ident("card_manifest", 20), "card_type": card_type, "labels": [{"language": "ja", "text": "fixture"}], "intended_outcome": "Notice the scoped contrast.", "languages": ["ja", "it"], "scope": {"community": "fixture-only"}, "graph_refs": {"focal": ["obj-1"], "contrast": ["obj-2"], "frame": [], "construal": [], "construction": [], "form": [], "residual": ["obj-3"], "claim": ["claim-1"], "evidence": ["ev-1"], "source": ["source-1"]}, "mechanics": {"cue": "Observe", "practice_protocol": "Choose and explain", "effect": "Contrast recognition", "misconception": "Translations are identical", "guardrails": ["candidate only"], "preserve_note": "Keep residual visible", "success_test": {"observable": "novel choice", "criterion": "choice plus explanation"}}, "lesson": {"duration_minutes": 5, "sequence": ["ground", "practice", "teach-back"], "variants": [], "prerequisite_ids": [], "contribution_invitation": "Propose; do not promote", "delayed_review": {"after_days": 2}}, "validation_facets": ["candidate"], "learner_data_policy": {"default_privacy": "private_local", "public_derivative_requires_consent": True, "raw_attempt_exportable": False}, "availability": {"state": "partial"}, "sync": {"state": "local-unacknowledged"}, "quality": {"observations": observations, "derived": derive_quality(observations)}, "extensions": {}}

    def test_nine_card_types_use_references_and_evidence_quality(self):
        for card_type in CARD_TYPES:
            card = self.card(card_type); card["identity"] = ident("card_manifest", 20 + list(sorted(CARD_TYPES)).index(card_type))
            result = validate_card_manifest(card)
            self.assertEqual(result["quality"]["derived"]["tier"], "grounded")
            self.assertEqual(result["quality"]["derived"]["earned_affixes"], ["sourced"])
        bad = self.card(); bad["quality"]["derived"]["tier"] = "legendary"
        with self.assertRaisesRegex(ContractError, "decorative_quality"):
            validate_card_manifest(bad)

    def test_construction_slots_and_parser_results_remain_candidate_only(self):
        slot = {"identity": ident("construction_slot", 31), "position": 0, "optional": False, "ordering_before": [], "ordering_after": [], "constraints": {"lexical_items": [], "semantic_types": ["participant"], "participant_roles": ["experiencer"], "morphology": [], "syntax": [], "registers": [], "prosody": [], "nested_construction_ids": ["construction-nested"], "allows_recursion": True, "max_depth": 2}, "extensions": {}}
        construction = {"identity": ident("construction", 30), "construction_kind": "partially_schematic", "languages": ["it"], "form": {"pattern": "mi manca X"}, "meaning_refs": ["meaning-1"], "fixedness": {"lexical": "constrained", "morphosyntactic": "constrained", "semantic": "open", "pragmatic": "constrained", "prosodic": "open"}, "slots": [slot], "extensions": {}}
        self.assertEqual(validate_construction(construction)["slots"][0]["constraints"]["max_depth"], 2)
        parse = {"parser_id": "fixture-parser", "utterance": "fixture", "language": "it", "scope": {}, "alternatives": [{"construction_id": "construction-1", "rank": 1, "score": 0.7, "evidence_ids": ["event-1"], "heuristic_id": "longest-match-fixture", "slot_bindings": {}, "residuals": ["unmatched"]}], "truth_effect": "candidate_only", "canonical_knowledge_changed": False, "extensions": {}}
        self.assertFalse(validate_parse_result(parse)["canonical_knowledge_changed"])
        parse["canonical_knowledge_changed"] = True
        with self.assertRaisesRegex(ContractError, "parser_promotion"):
            validate_parse_result(parse)


if __name__ == "__main__":
    unittest.main()
