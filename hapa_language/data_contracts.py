"""Dependency-free contracts for local corpora and expression opportunities.

The bulk data plane is deliberately stricter than the curated Card plane.  A
WikiDict row is an observed interwiki title alignment.  It is never, by itself,
translation equivalence, evidence of lexical absence, or permission to create
teaching knowledge.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, Mapping

from .contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_mapping,
    require_string,
    require_unique_strings,
    validate_extensions,
)


LANGUAGE_TAG_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

CORPUS_EVIDENCE_KINDS = frozenset(
    {
        "interwiki_title_alignment",
        "monolingual_title_membership",
        "lexical_sense_mapping",
        "usage_attestation",
        "parallel_context_attestation",
        "human_annotation",
    }
)

CORPUS_ELIGIBILITY = frozenset(
    {
        "eligible_namespace_zero",
        "quarantined_non_main_namespace",
        "quarantined_corrupt_source",
        "quarantined_conflict",
        "unknown_namespace",
        "ineligible_resource_gap",
    }
)

TARGET_REALIZATIONS = frozenset(
    {
        "exact_lexeme",
        "lexicalized_mwe",
        "broader",
        "narrower",
        "partial_overlap",
        "target_colexifies_senses",
        "productive_morphology_or_grammar",
        "free_paraphrase",
        "borrowing_or_transliteration",
        "culture_referential_lacuna",
        "no_evidence",
        "resource_gap",
    }
)

OPPORTUNITY_TRUTH_STATES = frozenset(
    {
        "mapping_gap_candidate",
        "lexical_gap_hypothesis",
        "reviewed_expression_opportunity",
        "resource_gap",
    }
)

OPPORTUNITY_REVIEW_STATES = frozenset(
    {
        "unreviewed",
        "evidence_pending",
        "bilingual_review_required",
        "bilingual_reviewed_candidate",
        "adjudication_required",
    }
)

CARD_TYPES = frozenset(
    {
        "concept",
        "contrast",
        "construction",
        "gesture",
        "sound_script",
        "pragmatic",
        "bridge",
        "bilingual_writer",
        "discovery",
    }
)

CARD_REVIEW_REQUIREMENTS = frozenset(
    {
        "bilingual_review",
        "community_scope_review",
        "teaching_curator_review",
        "rights_review",
        "natural_context_review",
        "pronunciation_review",
    }
)


def _language(value: Any, path: str) -> str:
    language = require_string(value, path)
    if not LANGUAGE_TAG_RE.fullmatch(language):
        fail("language_tag", path, "must be a BCP-47-shaped language tag")
    return language


def _digest(value: Any, path: str) -> str:
    digest = require_string(value, path)
    if not DIGEST_RE.fullmatch(digest):
        fail("digest", path, "must be a lowercase SHA-256 digest")
    return digest


def _const(value: Any, expected: Any, path: str) -> Any:
    if value != expected:
        fail("const", path, f"must equal {expected!r}")
    return value


def _source_locator(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    allowed = {"artifact_sha256", "path", "line", "source_revision"}
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path, allow_extensions=False)
    line = item["line"]
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        fail("range", f"{path}.line", "must be a positive integer")
    return {
        "artifact_sha256": _digest(item["artifact_sha256"], f"{path}.artifact_sha256"),
        "path": require_string(item["path"], f"{path}.path"),
        "line": line,
        "source_revision": require_string(item["source_revision"], f"{path}.source_revision"),
    }


def validate_corpus_edge(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate a direct evidence edge without permitting equivalence claims."""

    item = require_mapping(value, path)
    allowed = {
        "schema_version",
        "edge_id",
        "snapshot_id",
        "source_language",
        "target_language",
        "source_text",
        "target_text",
        "source_nfc",
        "target_nfc",
        "evidence_kind",
        "source_locator",
        "eligibility",
        "truth_status",
        "translation_equivalence_claimed",
        "lexical_absence_claimed",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)

    evidence_kind = require_string(item["evidence_kind"], f"{path}.evidence_kind")
    if evidence_kind not in CORPUS_EVIDENCE_KINDS:
        fail("evidence_kind", f"{path}.evidence_kind", "has an unsupported evidence kind")
    eligibility = require_string(item["eligibility"], f"{path}.eligibility")
    if eligibility not in CORPUS_ELIGIBILITY:
        fail("eligibility", f"{path}.eligibility", "has an unsupported eligibility state")
    truth_status = require_string(item["truth_status"], f"{path}.truth_status")
    if truth_status not in {"source_observation", "quarantined_source_observation", "coverage_unknown"}:
        fail("truth_status", f"{path}.truth_status", "cannot assert equivalence or absence")

    _const(item["translation_equivalence_claimed"], False, f"{path}.translation_equivalence_claimed")
    _const(item["lexical_absence_claimed"], False, f"{path}.lexical_absence_claimed")
    source_text = require_string(item["source_text"], f"{path}.source_text")
    target_text = require_string(item["target_text"], f"{path}.target_text")
    source_nfc = require_string(item["source_nfc"], f"{path}.source_nfc")
    target_nfc = require_string(item["target_nfc"], f"{path}.target_nfc")
    if evidence_kind == "interwiki_title_alignment":
        if eligibility == "eligible_namespace_zero" and truth_status != "source_observation":
            fail("truth_status", f"{path}.truth_status", "an eligible direct title row is only a source observation")
        if eligibility != "eligible_namespace_zero" and truth_status == "source_observation":
            fail("truth_status", f"{path}.truth_status", "an ineligible title row must stay quarantined or unknown")

    return {
        "schema_version": _const(item["schema_version"], "hapa.language.corpus-edge.v1", f"{path}.schema_version"),
        "edge_id": require_string(item["edge_id"], f"{path}.edge_id"),
        "snapshot_id": require_string(item["snapshot_id"], f"{path}.snapshot_id"),
        "source_language": _language(item["source_language"], f"{path}.source_language"),
        "target_language": _language(item["target_language"], f"{path}.target_language"),
        "source_text": source_text,
        "target_text": target_text,
        "source_nfc": source_nfc,
        "target_nfc": target_nfc,
        "evidence_kind": evidence_kind,
        "source_locator": _source_locator(item["source_locator"], f"{path}.source_locator"),
        "eligibility": eligibility,
        "truth_status": truth_status,
        "translation_equivalence_claimed": False,
        "lexical_absence_claimed": False,
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def validate_expression_opportunity(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate a candidate-only directional, sense-anchored opportunity."""

    item = require_mapping(value, path)
    allowed = {
        "schema_version",
        "opportunity_id",
        "source_language",
        "source_lexical_sense_id",
        "target_language",
        "target_realization",
        "truth_status",
        "snapshot_ids",
        "signal_ids",
        "lexical_evidence_ids",
        "usage_evidence_ids",
        "counterevidence_ids",
        "evidence_obligations",
        "review_status",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)

    realization = require_string(item["target_realization"], f"{path}.target_realization")
    if realization not in TARGET_REALIZATIONS:
        fail("target_realization", f"{path}.target_realization", "has an unsupported realization type")
    truth_status = require_string(item["truth_status"], f"{path}.truth_status")
    if truth_status not in OPPORTUNITY_TRUTH_STATES:
        fail("truth_status", f"{path}.truth_status", "must remain a candidate or reviewed hypothesis")
    review_status = require_string(item["review_status"], f"{path}.review_status")
    if review_status not in OPPORTUNITY_REVIEW_STATES:
        fail("review_status", f"{path}.review_status", "has an unsupported review state")

    snapshots = require_unique_strings(item["snapshot_ids"], f"{path}.snapshot_ids", allow_empty=False)
    signals = require_unique_strings(item["signal_ids"], f"{path}.signal_ids", allow_empty=False)
    lexical = require_unique_strings(item["lexical_evidence_ids"], f"{path}.lexical_evidence_ids")
    usage = require_unique_strings(item["usage_evidence_ids"], f"{path}.usage_evidence_ids")
    counterevidence = require_unique_strings(item["counterevidence_ids"], f"{path}.counterevidence_ids")
    obligations = require_unique_strings(item["evidence_obligations"], f"{path}.evidence_obligations")

    _const(item["candidate_only"], True, f"{path}.candidate_only")
    _const(item["accepted_for_teaching"], False, f"{path}.accepted_for_teaching")
    _const(item["publication_status"], "not_published", f"{path}.publication_status")

    source_language = _language(item["source_language"], f"{path}.source_language")
    target_language = _language(item["target_language"], f"{path}.target_language")
    if source_language.casefold() == target_language.casefold():
        fail("directed_pair", path, "source and target languages must differ")

    if truth_status == "reviewed_expression_opportunity" and review_status != "bilingual_reviewed_candidate":
        fail(
            "review_state",
            f"{path}.review_status",
            "a reviewed opportunity must carry an attributed bilingual reviewed-candidate state",
        )
    if truth_status == "lexical_gap_hypothesis":
        if realization != "free_paraphrase":
            fail("lexical_gap_gate", f"{path}.target_realization", "must be free_paraphrase")
        if not lexical or not usage:
            fail("lexical_gap_gate", path, "requires independent lexical and usage evidence")
        if set(lexical).intersection(usage):
            fail(
                "lexical_gap_gate",
                path,
                "lexical and usage evidence channels must use independent evidence identifiers",
            )
        if obligations:
            fail("lexical_gap_gate", f"{path}.evidence_obligations", "must be empty")
    if truth_status == "resource_gap" and realization != "resource_gap":
        fail("resource_gap", f"{path}.target_realization", "must remain a resource gap")
    if truth_status == "mapping_gap_candidate" and not obligations:
        fail("evidence_obligation", f"{path}.evidence_obligations", "a mapping candidate must declare missing evidence")

    return {
        "schema_version": _const(item["schema_version"], "hapa.language.expression-opportunity.v1", f"{path}.schema_version"),
        "opportunity_id": require_string(item["opportunity_id"], f"{path}.opportunity_id"),
        "source_language": source_language,
        "source_lexical_sense_id": require_string(item["source_lexical_sense_id"], f"{path}.source_lexical_sense_id"),
        "target_language": target_language,
        "target_realization": realization,
        "truth_status": truth_status,
        "snapshot_ids": snapshots,
        "signal_ids": signals,
        "lexical_evidence_ids": lexical,
        "usage_evidence_ids": usage,
        "counterevidence_ids": counterevidence,
        "evidence_obligations": obligations,
        "review_status": review_status,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def validate_card_candidate_brief(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate a deterministic proposal brief, never a teaching Card."""

    item = require_mapping(value, path)
    allowed = {
        "schema_version",
        "brief_id",
        "opportunity_id",
        "proposed_card_type",
        "proposed_mechanic",
        "graph_entity_ids",
        "claim_proposal_ids",
        "evidence_ids",
        "source_ids",
        "score_projection_id",
        "triage_action_id",
        "rights_status",
        "review_requirements",
        "missing_evidence",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)
    card_type = require_string(item["proposed_card_type"], f"{path}.proposed_card_type")
    if card_type not in CARD_TYPES:
        fail("card_type", f"{path}.proposed_card_type", "has an unsupported Card type")
    rights_status = require_string(item["rights_status"], f"{path}.rights_status")
    if rights_status not in {"verified_local_sources", "review_required", "blocked_missing_rights"}:
        fail("rights_status", f"{path}.rights_status", "has an unsupported rights state")
    evidence = require_unique_strings(item["evidence_ids"], f"{path}.evidence_ids", allow_empty=False)
    reviews = require_unique_strings(item["review_requirements"], f"{path}.review_requirements", allow_empty=False)
    unsupported_reviews = sorted(set(reviews) - CARD_REVIEW_REQUIREMENTS)
    if unsupported_reviews:
        fail(
            "review_requirement",
            f"{path}.review_requirements",
            "contains an unsupported review requirement",
        )
    _const(item["candidate_only"], True, f"{path}.candidate_only")
    _const(item["accepted_for_teaching"], False, f"{path}.accepted_for_teaching")
    _const(item["publication_status"], "not_published", f"{path}.publication_status")
    return {
        "schema_version": _const(item["schema_version"], "hapa.language.card-candidate-brief.v1", f"{path}.schema_version"),
        "brief_id": require_string(item["brief_id"], f"{path}.brief_id"),
        "opportunity_id": require_string(item["opportunity_id"], f"{path}.opportunity_id"),
        "proposed_card_type": card_type,
        "proposed_mechanic": require_string(item["proposed_mechanic"], f"{path}.proposed_mechanic"),
        "graph_entity_ids": require_unique_strings(item["graph_entity_ids"], f"{path}.graph_entity_ids", allow_empty=False),
        "claim_proposal_ids": require_unique_strings(item["claim_proposal_ids"], f"{path}.claim_proposal_ids"),
        "evidence_ids": evidence,
        "source_ids": require_unique_strings(item["source_ids"], f"{path}.source_ids", allow_empty=False),
        "score_projection_id": require_string(item["score_projection_id"], f"{path}.score_projection_id"),
        "triage_action_id": require_string(item["triage_action_id"], f"{path}.triage_action_id"),
        "rights_status": rights_status,
        "review_requirements": reviews,
        "missing_evidence": require_unique_strings(item["missing_evidence"], f"{path}.missing_evidence"),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def copy_json_object(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Return an isolated JSON-shaped copy for future contract adapters."""

    return copy.deepcopy(dict(value))
