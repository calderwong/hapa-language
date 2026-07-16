import copy
import hashlib
import json
import unittest

from hapa_language.card_forge import (
    CardForgeError,
    forge_card_candidate,
    inspect_card_opportunity,
    normalize_forge_content,
    validate_card_candidate_forge,
    validate_card_opportunity_marker,
)
from hapa_language.data_contracts import validate_card_candidate_brief
from hapa_language.domain.cards import validate_card_manifest
from hapa_language.domain.claims import validate_claim
from hapa_language.domain.meaning import validate_meaning_graph
from hapa_language.opportunity_evaluation import (
    PENALTY_COMPONENT_WEIGHTS,
    POSITIVE_COMPONENT_WEIGHTS,
    score_opportunity,
)
from hapa_language.opportunity_registry import stable_action_id


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def reseal_marker(marker):
    basis = copy.deepcopy(marker)
    basis.pop("marker_id", None)
    basis.pop("marker_sha256", None)
    marker_sha256 = digest(basis)
    marker["marker_sha256"] = marker_sha256
    marker["marker_id"] = (
        "urn:hapa:language:card-opportunity-marker:sha256:" + marker_sha256
    )


def reseal_forge(receipt):
    basis = copy.deepcopy(receipt)
    basis.pop("forge_id", None)
    basis.pop("receipt_sha256", None)
    receipt_sha256 = digest(basis)
    receipt["receipt_sha256"] = receipt_sha256
    receipt["forge_id"] = (
        "urn:hapa:language:card-candidate-forge:sha256:" + receipt_sha256
    )


def opportunity(
    realization="free_paraphrase",
    *,
    truth_status="reviewed_expression_opportunity",
    review_status="bilingual_reviewed_candidate",
    obligations=None,
    identifier="opportunity:en-it:fixture-1",
):
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": identifier,
        "source_language": "en",
        "source_lexical_sense_id": "sense:en:fixture-1:v1",
        "target_language": "it",
        "target_realization": realization,
        "truth_status": truth_status,
        "snapshot_ids": ["snapshot:wikidict:fixture:v1"],
        "signal_ids": ["signal:fixture:1"],
        "lexical_evidence_ids": ["evidence:lexical:1"],
        "usage_evidence_ids": ["evidence:usage:1"],
        "counterevidence_ids": [],
        "evidence_obligations": list(obligations or []),
        "review_status": review_status,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {},
    }


def value_score(
    item=None,
    *,
    calibration="pair_calibrated",
    rights=True,
    integrity=True,
    provenance=True,
    resource_complete=True,
    blocking=False,
    component_value=6500,
    component_updates=None,
):
    item = item or opportunity()
    names = set(POSITIVE_COMPONENT_WEIGHTS) | set(PENALTY_COMPONENT_WEIGHTS)
    components = {name: component_value for name in names}
    components.update(component_updates or {})
    component_evidence = {
        name: ([] if value == 0 else ["evidence:component:%s" % name])
        for name, value in components.items()
    }
    return score_opportunity(
        {
            "opportunity_id": item["opportunity_id"],
            "source_language": item["source_language"],
            "target_language": item["target_language"],
            "domain": "everyday",
            "truth_status": item["truth_status"],
            "review_status": item["review_status"],
            "calibration_status": calibration,
            "scientific_confidence_basis_points": 7400,
            "components": components,
            "evidence_obligations": list(item["evidence_obligations"]),
            "blocking_counterevidence": blocking,
            "component_evidence_ids": component_evidence,
            "hard_gates": {
                "provenance_verified": provenance,
                "rights_cleared": rights,
                "integrity_verified": integrity,
                "resource_complete": resource_complete,
                "duplicate_of": None,
                "superseded_by": None,
            },
        }
    )


def content(*, focus="expression_relation", pronunciation=False, realization=None):
    evidence = [
        "evidence:context:1",
        "evidence:lexical:1",
        "evidence:register:1",
        "evidence:usage:1",
    ]
    reviews = [
        "bilingual_review",
        "natural_context_review",
        "teaching_curator_review",
    ]
    pronunciation_packet = {
        "relevant": pronunciation,
        "value": "ri.zer.va'tet.tsa" if pronunciation else None,
        "system": "fixture-phonetic" if pronunciation else None,
        "evidence_ids": ["evidence:pronunciation:1"] if pronunciation else [],
    }
    if pronunciation:
        evidence.append("evidence:pronunciation:1")
        reviews.append("pronunciation_review")
    if realization == "culture_referential_lacuna":
        reviews.append("community_scope_review")
    return {
        "schema_version": "hapa.language.card-forge-content.v1",
        "teaching_focus": focus,
        "source_expression": "privacy",
        "target_expression": "riservatezza personale",
        "exact_sense_id": "sense:en:fixture-1:v1",
        "sense_definition": "control over access to personal life",
        "natural_explanation": (
            "The target expression distributes the reviewed sense across a "
            "scoped phrase and context."
        ),
        "pronunciation": pronunciation_packet,
        "context": {
            "text": "La riservatezza personale va rispettata.",
            "language": "it",
            "source_id": "source:context:1",
            "evidence_id": "evidence:context:1",
            "rights_cleared": True,
        },
        "register": {
            "label": "neutral",
            "scope_note": "contemporary general usage",
            "evidence_ids": ["evidence:register:1"],
        },
        "evidence_ids": evidence,
        "source_ids": ["source:context:1", "source:lexical:1"],
        "review_requirements": reviews,
        "author": {"actor_id": "actor:fixture:curator", "roles": ["curator"]},
        "scope": {
            "regions": ["IT"],
            "communities": ["general"],
            "age_groups": ["adult"],
            "registers": ["neutral"],
            "interaction_contexts": ["conversation"],
            "media": ["text"],
            "time": {"as_of": "2026-07-16"},
        },
        "extensions": {},
    }


def action(item=None, packet=None, *, action_name="mark_card_candidate"):
    item = item or opportunity()
    packet = packet or content()
    key = "mark-card-candidate:fixture-1"
    return {
        "schema_version": "hapa.language.opportunity-triage.v1",
        "action_id": stable_action_id(item["opportunity_id"], key),
        "opportunity_id": item["opportunity_id"],
        "sequence": 1,
        "expected_version": 0,
        "idempotency_key": key,
        "occurred_at": "2026-07-16T12:00:00.000Z",
        "actor_id": "actor:fixture:curator",
        "action": action_name,
        "reason_code": "reason:fixture:card-ready",
        "evidence_ids": list(packet["evidence_ids"]),
        "privacy_class": "local_private",
        "export_class": "never",
        "publication_side_effect": False,
        "accepted_for_teaching": False,
        "extensions": {},
    }


class CardOpportunityMarkerTests(unittest.TestCase):
    def test_ready_marker_reports_every_gate_and_waits_for_append_only_mark(self):
        item = opportunity()
        packet = content()
        score = value_score(item)
        premark = inspect_card_opportunity(item, score, content=packet)
        self.assertTrue(premark["marking_allowed"])
        self.assertFalse(premark["drafting_allowed"])
        self.assertEqual(premark["route"], "private_curator_marking")
        self.assertEqual(
            premark["gate_results"]["marker_action"]["reason_codes"],
            ["card_forge.marker_action.required"],
        )
        self.assertEqual(
            set(premark["gate_results"]),
            {
                "rights",
                "integrity",
                "sense",
                "evidence",
                "calibration",
                "review",
                "value",
                "card_readiness",
                "obligations",
                "marker_action",
            },
        )
        marked = inspect_card_opportunity(
            item, score, content=packet, triage_action=action(item, packet)
        )
        self.assertTrue(marked["drafting_allowed"])
        self.assertEqual(marked["route"], "card_candidate_drafting")
        self.assertEqual(marked["reason_codes"], [])
        self.assertTrue(marked["candidate_only"])
        self.assertFalse(marked["accepted_for_teaching"])
        self.assertFalse(marked["publication_side_effect"])
        self.assertEqual(validate_card_opportunity_marker(marked), marked)

    def test_resource_gap_routes_only_to_data_repair(self):
        item = opportunity(
            "resource_gap",
            truth_status="resource_gap",
            review_status="evidence_pending",
            obligations=["acquire target resource"],
        )
        score = value_score(item, resource_complete=False)
        result = forge_card_candidate(item, score, content=content())
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["marker"]["route"], "data_repair")
        self.assertTrue(result["marker"]["resource_gap"])
        self.assertFalse(result["marker"]["marking_allowed"])
        self.assertIsNone(result["brief"])
        self.assertTrue(
            all(envelope["value"] is None for envelope in result["artifacts"].values())
        )

    def test_missing_content_is_typed_and_never_fabricated(self):
        item = opportunity()
        result = forge_card_candidate(item, value_score(item), content={})
        marker = result["marker"]
        self.assertEqual(result["status"], "blocked")
        self.assertIn("exact_sense_id", marker["missing_content"])
        self.assertIn("natural_explanation", marker["missing_content"])
        self.assertIn("context.text", marker["missing_content"])
        self.assertIn("pronunciation.relevant", marker["missing_content"])
        self.assertIn("register.label", marker["missing_content"])
        self.assertIn("source_ids", marker["missing_content"])
        self.assertIsNone(result["brief"])
        for envelope in result["artifacts"].values():
            self.assertEqual(envelope["status"], "not_generated")
            self.assertIsNone(envelope["value"])

    def test_rights_integrity_sense_calibration_review_value_and_obligations_fail_closed(self):
        item = opportunity()
        packet = content()
        packet["context"]["rights_cleared"] = False
        packet["exact_sense_id"] = "sense:en:different"
        score = value_score(
            item,
            rights=False,
            integrity=False,
            provenance=False,
            calibration="pair_uncalibrated",
            blocking=True,
            component_updates={"card_readiness": 0},
        )
        marker = inspect_card_opportunity(item, score, content=packet)
        self.assertFalse(marker["gate_results"]["rights"]["passed"])
        self.assertFalse(marker["gate_results"]["integrity"]["passed"])
        self.assertFalse(marker["gate_results"]["sense"]["passed"])
        self.assertFalse(marker["gate_results"]["evidence"]["passed"])
        self.assertFalse(marker["gate_results"]["calibration"]["passed"])
        self.assertFalse(marker["gate_results"]["value"]["passed"])
        self.assertEqual(marker["rights_status"], "blocked_missing_rights")
        self.assertFalse(marker["marking_allowed"])

        pending = opportunity(
            truth_status="mapping_gap_candidate",
            review_status="evidence_pending",
            obligations=["independent usage evidence"],
        )
        pending_marker = inspect_card_opportunity(
            pending, value_score(pending), content=content()
        )
        self.assertFalse(pending_marker["gate_results"]["review"]["passed"])
        self.assertFalse(pending_marker["gate_results"]["obligations"]["passed"])

    def test_pronunciation_is_required_only_after_relevance_is_explicit(self):
        item = opportunity()
        packet = content(pronunciation=True)
        packet["pronunciation"]["value"] = None
        packet["pronunciation"]["evidence_ids"] = []
        packet["evidence_ids"].remove("evidence:pronunciation:1")
        marker = inspect_card_opportunity(item, value_score(item), content=packet)
        self.assertIn(
            "card_forge.card_readiness.pronunciation_value_required",
            marker["reason_codes"],
        )
        self.assertIn(
            "card_forge.evidence.pronunciation_evidence_required",
            marker["reason_codes"],
        )
        irrelevant = content(pronunciation=False)
        marker = inspect_card_opportunity(item, value_score(item), content=irrelevant)
        self.assertNotIn("pronunciation.value", marker["missing_content"])

    def test_marker_action_must_bind_opportunity_and_all_evidence(self):
        item = opportunity()
        packet = content()
        incomplete = action(item, packet)
        incomplete["evidence_ids"] = ["evidence:lexical:1"]
        marker = inspect_card_opportunity(
            item,
            value_score(item),
            content=packet,
            triage_action=incomplete,
        )
        self.assertIn(
            "card_forge.marker_action.evidence_unbound", marker["reason_codes"]
        )
        wrong = action(item, packet, action_name="shortlist")
        marker = inspect_card_opportunity(
            item, value_score(item), content=packet, triage_action=wrong
        )
        self.assertIn("card_forge.marker_action.wrong_action", marker["reason_codes"])

    def test_marker_tamper_is_detected(self):
        item = opportunity()
        packet = content()
        marker = inspect_card_opportunity(
            item,
            value_score(item),
            content=packet,
            triage_action=action(item, packet),
        )
        marker["route"] = "data_repair"
        with self.assertRaises(CardForgeError):
            validate_card_opportunity_marker(marker)

    def test_resealed_marker_cannot_invent_a_mechanic_or_route(self):
        item = opportunity()
        packet = content()
        marker = inspect_card_opportunity(
            item,
            value_score(item),
            content=packet,
            triage_action=action(item, packet),
        )
        marker["proposed_card_type"] = "concept"
        reseal_marker(marker)
        with self.assertRaisesRegex(CardForgeError, "mechanic_mapping"):
            validate_card_opportunity_marker(marker)


class CardCandidateForgeTests(unittest.TestCase):
    def _forge(self, realization="free_paraphrase", *, focus="expression_relation"):
        item = opportunity(realization)
        packet = content(focus=focus, realization=realization)
        return forge_card_candidate(
            item,
            value_score(item),
            content=packet,
            triage_action=action(item, packet),
        )

    def test_ready_forge_validates_every_existing_domain_contract(self):
        result = self._forge()
        self.assertEqual(result["status"], "proposal_ready")
        self.assertEqual(result["brief"]["proposed_card_type"], "bridge")
        self.assertEqual(result["brief"]["proposed_mechanic"], "expression-compression")
        self.assertEqual(validate_card_candidate_brief(result["brief"]), result["brief"])
        card = result["artifacts"]["card_manifest"]["value"]
        graph = result["artifacts"]["meaning_graph"]["value"]
        claim = result["artifacts"]["claim"]["value"]
        self.assertEqual(validate_card_manifest(card), card)
        self.assertEqual(validate_meaning_graph(graph), graph)
        self.assertEqual(validate_claim(claim), claim)
        self.assertIn("candidate", card["validation_facets"])
        self.assertEqual(claim["origin_kind"], "machine_proposal")
        self.assertTrue(claim["extensions"]["hapa.language.proposal-only"])
        self.assertFalse(claim["extensions"]["hapa.language.accepted-for-teaching"])
        self.assertTrue(result["candidate_only"])
        self.assertFalse(result["authoritative_card_created"])
        self.assertFalse(result["publication_side_effect"])
        self.assertEqual(validate_card_candidate_forge(result), result)

    def test_frozen_realization_and_register_mechanic_mappings(self):
        cases = {
            "free_paraphrase": ("bridge", "expression-compression"),
            "broader": ("contrast", "contrast"),
            "narrower": ("contrast", "contrast"),
            "target_colexifies_senses": ("contrast", "contrast"),
            "lexicalized_mwe": ("construction", "phrase"),
            "productive_morphology_or_grammar": ("construction", "construction"),
            "culture_referential_lacuna": ("concept", "context"),
        }
        for realization, expected in cases.items():
            with self.subTest(realization=realization):
                result = self._forge(realization)
                self.assertEqual(
                    (
                        result["brief"]["proposed_card_type"],
                        result["brief"]["proposed_mechanic"],
                    ),
                    expected,
                )
        register = self._forge("free_paraphrase", focus="register_choice")
        self.assertEqual(register["brief"]["proposed_card_type"], "pragmatic")
        self.assertEqual(register["brief"]["proposed_mechanic"], "usage-choice")

    def test_unmapped_realization_stays_a_typed_design_obligation(self):
        item = opportunity("exact_lexeme")
        packet = content()
        result = forge_card_candidate(
            item,
            value_score(item),
            content=packet,
            triage_action=action(item, packet),
        )
        self.assertEqual(result["status"], "blocked")
        self.assertIn(
            "card_forge.card_readiness.target_realization_not_mapped",
            result["marker"]["reason_codes"],
        )
        self.assertIsNone(result["brief"])

    def test_idempotency_survives_set_order_and_input_mutation(self):
        item = opportunity()
        packet = content()
        triage = action(item, packet)
        first = forge_card_candidate(
            item, value_score(item), content=packet, triage_action=triage
        )
        reordered_item = copy.deepcopy(item)
        for field in (
            "snapshot_ids",
            "signal_ids",
            "lexical_evidence_ids",
            "usage_evidence_ids",
        ):
            reordered_item[field].reverse()
        reordered_packet = copy.deepcopy(packet)
        for field in ("evidence_ids", "source_ids", "review_requirements"):
            reordered_packet[field].reverse()
        reordered_packet["scope"]["regions"].reverse()
        reordered_action = copy.deepcopy(triage)
        reordered_action["evidence_ids"].reverse()
        replay = forge_card_candidate(
            reordered_item,
            value_score(reordered_item),
            content=reordered_packet,
            triage_action=reordered_action,
        )
        self.assertEqual(replay, first)
        packet["natural_explanation"] = "mutated after forge"
        item["snapshot_ids"].append("snapshot:mutated")
        self.assertNotIn("mutated", str(first))

    def test_forge_receipt_rejects_authority_and_artifact_tamper(self):
        result = self._forge()
        authority = copy.deepcopy(result)
        authority["accepted_for_teaching"] = True
        with self.assertRaisesRegex(CardForgeError, "authority_boundary"):
            validate_card_candidate_forge(authority)
        artifact = copy.deepcopy(result)
        artifact["artifacts"]["claim"]["value"]["origin_kind"] = "accepted"
        with self.assertRaises(CardForgeError):
            validate_card_candidate_forge(artifact)
        published = copy.deepcopy(result)
        published["brief"]["publication_status"] = "published"
        with self.assertRaises(CardForgeError):
            validate_card_candidate_forge(published)

    def test_resealed_embedded_card_cannot_claim_teaching_acceptance(self):
        result = self._forge()
        result["artifacts"]["card_manifest"]["value"]["validation_facets"].append(
            "accepted_for_teaching"
        )
        reseal_forge(result)
        with self.assertRaisesRegex(CardForgeError, "authority_boundary"):
            validate_card_candidate_forge(result)

    def test_content_contract_rejects_unknown_fields_and_nonfinite_json(self):
        packet = content()
        packet["invented_answer"] = "silently trust me"
        with self.assertRaisesRegex(CardForgeError, "unknown_field"):
            normalize_forge_content(packet)
        packet = content()
        packet["extensions"] = {"hapa.language.bad": float("nan")}
        with self.assertRaises(CardForgeError):
            normalize_forge_content(packet)


if __name__ == "__main__":
    unittest.main()
