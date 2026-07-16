"""Directional expression-opportunity taxonomy and append-only decision contract.

This module freezes the vocabulary shared by later discovery, classification,
triage, and Card-forging work.  It deliberately has no storage or publication
side effects.  WikiDict observations may seed review, but only independent
lexical-sense/POS and usage evidence can support promotion beyond a mapping
candidate.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_string,
    require_unique_strings,
    validate_extensions,
)


TAXONOMY_SCHEMA_VERSION = "hapa.language.expression-opportunity-taxonomy.v1"
REVISION_SCHEMA_VERSION = "hapa.language.expression-opportunity-revision.v1"

SUPPORTED_LANGUAGES: Tuple[str, ...] = ("en", "it", "ja", "zh", "vi", "ko")
DIRECTED_LANGUAGE_PAIRS: Tuple[Tuple[str, str], ...] = tuple(
    (source, target)
    for source in SUPPORTED_LANGUAGES
    for target in SUPPORTED_LANGUAGES
    if source != target
)

TARGET_REALIZATIONS: Tuple[str, ...] = (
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
)

REALIZATION_FAMILIES: Mapping[str, str] = MappingProxyType({
    "exact_lexeme": "lexical",
    "lexicalized_mwe": "multiword",
    "broader": "semantic_relation",
    "narrower": "semantic_relation",
    "partial_overlap": "semantic_relation",
    "target_colexifies_senses": "colexification",
    "productive_morphology_or_grammar": "grammar",
    "free_paraphrase": "paraphrase",
    "borrowing_or_transliteration": "borrowing",
    "culture_referential_lacuna": "culture",
    "no_evidence": "evidence_state",
    "resource_gap": "evidence_state",
})

TRUTH_STATES: Tuple[str, ...] = (
    "mapping_gap_candidate",
    "lexical_gap_hypothesis",
    "reviewed_expression_opportunity",
    "resource_gap",
)

REVIEW_STATES: Tuple[str, ...] = (
    "unreviewed",
    "evidence_pending",
    "bilingual_review_required",
    "bilingual_reviewed_candidate",
    "adjudication_required",
)

LIFECYCLE_STAGES: Tuple[str, ...] = (
    "seeded",
    "review",
    "candidate_drafting",
    "publication",
    "data_repair",
)

ROUTES: Tuple[str, ...] = (
    "opportunity_review",
    "data_repair",
    "card_candidate_drafting",
    "governed_publication",
)

EVIDENCE_KINDS: Tuple[str, ...] = (
    "interwiki_title_alignment_only",
    "monolingual_title_membership_only",
    "independent_lexical_sense_pos",
    "independent_usage_corpus",
    "bilingual_review",
    "counterevidence",
)

WIKIDICT_EVIDENCE_KINDS = frozenset(
    {"interwiki_title_alignment_only", "monolingual_title_membership_only"}
)

EVIDENCE_SUPPORTS: Tuple[str, ...] = (
    "alignment_seed",
    "source_sense_identity",
    "target_realization",
    "usage_corroboration",
    "review_decision",
    "counterevidence",
)

COUNTEREVIDENCE_STATUSES: Tuple[str, ...] = (
    "unresolved",
    "adjudicated_nonblocking",
    "blocking",
)

_EVIDENCE_KIND_SUPPORTS: Mapping[str, frozenset] = MappingProxyType(
    {
        "interwiki_title_alignment_only": frozenset({"alignment_seed"}),
        "monolingual_title_membership_only": frozenset({"alignment_seed"}),
        "independent_lexical_sense_pos": frozenset(
            {"source_sense_identity", "target_realization"}
        ),
        "independent_usage_corpus": frozenset({"usage_corroboration"}),
        "bilingual_review": frozenset({"review_decision", "target_realization"}),
        "counterevidence": frozenset({"counterevidence"}),
    }
)

_ALLOWED_TRANSITIONS: Mapping[str, frozenset] = MappingProxyType({
    "seeded": frozenset({"seeded", "review", "data_repair"}),
    "review": frozenset({"review", "candidate_drafting", "data_repair"}),
    "candidate_drafting": frozenset(
        {"candidate_drafting", "review", "publication", "data_repair"}
    ),
    "publication": frozenset({"publication", "review", "data_repair"}),
    "data_repair": frozenset({"data_repair", "review"}),
})

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_OPPORTUNITY_ID_PREFIX = "hapa.language.expression-opportunity:"


def _canonical_json(value: Any) -> bytes:
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        fail("canonical_json", "$", "must contain finite JSON values: %s" % exc)
    return encoded.encode("utf-8")


def _supported_language(value: Any, path: str) -> str:
    language = require_string(value, path)
    if language not in SUPPORTED_LANGUAGES:
        fail("language", path, "must be one of the six frozen taxonomy languages")
    return language


def _exact_bool(value: Any, expected: bool, path: str) -> bool:
    if not isinstance(value, bool) or value is not expected:
        fail("const", path, "must equal %s" % ("true" if expected else "false"))
    return expected


def _positive_integer(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        fail("range", path, "must be a positive integer")
    return value


def _optional_digest(value: Any, path: str) -> Optional[str]:
    if value is None:
        return None
    digest = require_string(value, path)
    if not _DIGEST_RE.fullmatch(digest):
        fail("digest", path, "must be a lowercase SHA-256 digest")
    return digest


def _validate_source_sense(value: Any, path: str) -> Dict[str, str]:
    item = require_mapping(value, path)
    allowed = {"lexical_sense_id", "version", "language", "part_of_speech"}
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path, allow_extensions=False)
    return {
        "lexical_sense_id": require_string(
            item["lexical_sense_id"], "%s.lexical_sense_id" % path
        ),
        "version": require_string(item["version"], "%s.version" % path),
        "language": _supported_language(item["language"], "%s.language" % path),
        "part_of_speech": require_string(
            item["part_of_speech"], "%s.part_of_speech" % path
        ),
    }


def make_opportunity_id(
    source_language: str,
    target_language: str,
    source_lexical_sense: Mapping[str, Any],
    scope_id: str,
) -> str:
    """Return the stable identity for one source sense in one direction."""

    source = _supported_language(source_language, "$.source_language")
    target = _supported_language(target_language, "$.target_language")
    if source == target:
        fail("directed_pair", "$", "source and target languages must differ")
    sense = _validate_source_sense(source_lexical_sense, "$.source_lexical_sense")
    if sense["language"] != source:
        fail(
            "sense_language",
            "$.source_lexical_sense.language",
            "must equal source_language",
        )
    scope = require_string(scope_id, "$.scope_id")
    identity_basis = {
        "schema_version": TAXONOMY_SCHEMA_VERSION,
        "source_language": source,
        "target_language": target,
        "source_lexical_sense": sense,
        "scope_id": scope,
    }
    digest = hashlib.sha256(_canonical_json(identity_basis)).hexdigest()
    return _OPPORTUNITY_ID_PREFIX + digest


def _validate_evidence_fact(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    allowed = {
        "evidence_id",
        "opportunity_id",
        "kind",
        "source_id",
        "source_revision",
        "independence_key",
        "scope_id",
        "target_realization",
        "supports",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)

    kind = require_string(item["kind"], "%s.kind" % path)
    if kind not in EVIDENCE_KINDS:
        fail("evidence_kind", "%s.kind" % path, "has an unsupported evidence kind")
    supports = require_unique_strings(
        item["supports"], "%s.supports" % path, allow_empty=False
    )
    unsupported = sorted(set(supports) - set(EVIDENCE_SUPPORTS))
    if unsupported:
        fail(
            "evidence_support",
            "%s.supports" % path,
            "has unsupported roles: %s" % ", ".join(unsupported),
        )

    support_set = set(supports)
    disallowed_for_kind = sorted(support_set - _EVIDENCE_KIND_SUPPORTS[kind])
    if disallowed_for_kind:
        fail(
            "evidence_support",
            "%s.supports" % path,
            "%s cannot support: %s" % (kind, ", ".join(disallowed_for_kind)),
        )
    if kind in WIKIDICT_EVIDENCE_KINDS and support_set != {"alignment_seed"}:
        fail(
            "wikidict_boundary",
            "%s.supports" % path,
            "WikiDict evidence may support alignment_seed only",
        )
    if kind == "independent_lexical_sense_pos" and not support_set.intersection(
        {"source_sense_identity", "target_realization"}
    ):
        fail(
            "evidence_support",
            "%s.supports" % path,
            "lexical evidence must support sense identity or target realization",
        )
    if kind == "independent_usage_corpus" and "usage_corroboration" not in support_set:
        fail(
            "evidence_support",
            "%s.supports" % path,
            "usage evidence must support usage_corroboration",
        )
    if kind == "bilingual_review" and "review_decision" not in support_set:
        fail(
            "evidence_support",
            "%s.supports" % path,
            "review evidence must support review_decision",
        )
    if kind == "counterevidence" and support_set != {"counterevidence"}:
        fail(
            "evidence_support",
            "%s.supports" % path,
            "counterevidence facts may support counterevidence only",
        )

    target_realization = item["target_realization"]
    if target_realization is not None:
        target_realization = require_string(
            target_realization, "%s.target_realization" % path
        )
        if target_realization not in TARGET_REALIZATIONS:
            fail(
                "target_realization",
                "%s.target_realization" % path,
                "has an unsupported realization label",
            )
    if kind in WIKIDICT_EVIDENCE_KINDS and target_realization is not None:
        fail(
            "wikidict_boundary",
            "%s.target_realization" % path,
            "WikiDict seed facts cannot assert a realization",
        )
    if support_set.intersection(
        {"target_realization", "usage_corroboration", "review_decision", "counterevidence"}
    ) and target_realization is None:
        fail(
            "evidence_scope",
            "%s.target_realization" % path,
            "this evidence role must bind one exact target realization",
        )

    return {
        "evidence_id": require_string(item["evidence_id"], "%s.evidence_id" % path),
        "opportunity_id": require_string(
            item["opportunity_id"], "%s.opportunity_id" % path
        ),
        "kind": kind,
        "source_id": require_string(item["source_id"], "%s.source_id" % path),
        "source_revision": require_string(
            item["source_revision"], "%s.source_revision" % path
        ),
        "independence_key": require_string(
            item["independence_key"], "%s.independence_key" % path
        ),
        "scope_id": require_string(item["scope_id"], "%s.scope_id" % path),
        "target_realization": target_realization,
        "supports": sorted(supports),
        "extensions": validate_extensions(item["extensions"], "%s.extensions" % path),
    }


def _evidence_by_kind(facts: Sequence[Mapping[str, Any]], kind: str) -> List[Mapping[str, Any]]:
    return [fact for fact in facts if fact["kind"] == kind]


def _has_support(facts: Sequence[Mapping[str, Any]], support: str) -> bool:
    return any(support in fact["supports"] for fact in facts)


def _validate_independent_corroboration(
    facts: Sequence[Mapping[str, Any]], realization: str, path: str
) -> None:
    lexical = _evidence_by_kind(facts, "independent_lexical_sense_pos")
    lexical_identity = [
        fact for fact in lexical if "source_sense_identity" in fact["supports"]
    ]
    lexical_target = [
        fact
        for fact in lexical
        if fact["target_realization"] == realization
        and "target_realization" in fact["supports"]
    ]
    usage = [
        fact
        for fact in _evidence_by_kind(facts, "independent_usage_corpus")
        if fact["target_realization"] == realization
        and "usage_corroboration" in fact["supports"]
    ]
    if not lexical_identity or not lexical_target or not usage:
        fail(
            "corroboration_gate",
            path,
            "requires realization-bound lexical-sense/POS and usage evidence",
        )
    used_lexical = {
        fact["evidence_id"]: fact for fact in lexical_identity + lexical_target
    }.values()
    lexical_sources = {fact["independence_key"] for fact in used_lexical}
    usage_sources = {fact["independence_key"] for fact in usage}
    if lexical_sources.intersection(usage_sources):
        fail(
            "corroboration_independence",
            path,
            "lexical and usage evidence require disjoint source-custody keys",
        )


def _validate_counterevidence_dispositions(
    value: Any,
    facts: Sequence[Mapping[str, Any]],
    path: str,
) -> List[Dict[str, Optional[str]]]:
    counter_facts = {
        fact["evidence_id"]: fact
        for fact in facts
        if fact["kind"] == "counterevidence"
    }
    review_facts = {
        fact["evidence_id"]: fact
        for fact in facts
        if fact["kind"] == "bilingual_review"
        and "review_decision" in fact["supports"]
    }
    dispositions: List[Dict[str, Optional[str]]] = []
    seen = set()
    for index, raw in enumerate(require_list(value, path)):
        item_path = "%s[%d]" % (path, index)
        item = require_mapping(raw, item_path)
        allowed = {"evidence_id", "status", "review_evidence_id"}
        require_fields(item, allowed, item_path)
        reject_unknown_fields(item, allowed, item_path, allow_extensions=False)
        evidence_id = require_string(item["evidence_id"], "%s.evidence_id" % item_path)
        if evidence_id in seen:
            fail("unique", path, "must not repeat counterevidence dispositions")
        if evidence_id not in counter_facts:
            fail(
                "counterevidence_disposition",
                "%s.evidence_id" % item_path,
                "must reference a counterevidence fact in this opportunity",
            )
        seen.add(evidence_id)
        status = require_string(item["status"], "%s.status" % item_path)
        if status not in COUNTEREVIDENCE_STATUSES:
            fail(
                "counterevidence_disposition",
                "%s.status" % item_path,
                "has an unsupported disposition",
            )
        review_evidence_id = item["review_evidence_id"]
        if status == "unresolved":
            if review_evidence_id is not None:
                fail(
                    "counterevidence_disposition",
                    "%s.review_evidence_id" % item_path,
                    "unresolved counterevidence cannot claim an adjudication review",
                )
        else:
            if review_evidence_id is None:
                fail(
                    "counterevidence_disposition",
                    "%s.review_evidence_id" % item_path,
                    "a reviewed disposition requires bilingual-review evidence",
                )
            review_evidence_id = require_string(
                review_evidence_id, "%s.review_evidence_id" % item_path
            )
            if review_evidence_id not in review_facts:
                fail(
                    "counterevidence_disposition",
                    "%s.review_evidence_id" % item_path,
                    "must reference realization-bound bilingual-review evidence",
                )
            if (
                review_facts[review_evidence_id]["target_realization"]
                != counter_facts[evidence_id]["target_realization"]
            ):
                fail(
                    "counterevidence_disposition",
                    "%s.review_evidence_id" % item_path,
                    "must review the same realization as the counterevidence fact",
                )
        dispositions.append(
            {
                "evidence_id": evidence_id,
                "status": status,
                "review_evidence_id": review_evidence_id,
            }
        )
    if seen != set(counter_facts):
        missing = sorted(set(counter_facts) - seen)
        fail(
            "counterevidence_disposition",
            path,
            "must disposition every counterevidence fact: %s" % ", ".join(missing),
        )
    return sorted(dispositions, key=lambda item: str(item["evidence_id"]))


def _expected_route(stage: str, truth_status: str) -> str:
    if truth_status == "resource_gap" or stage == "data_repair":
        return "data_repair"
    if stage in {"seeded", "review"}:
        return "opportunity_review"
    if stage == "candidate_drafting":
        return "card_candidate_drafting"
    return "governed_publication"


def validate_opportunity_revision(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate one immutable decision revision and return a detached copy."""

    item = require_mapping(value, path)
    allowed = {
        "schema_version",
        "opportunity_id",
        "decision_id",
        "revision",
        "previous_revision_digest",
        "source_language",
        "target_language",
        "source_lexical_sense",
        "scope_id",
        "target_realization",
        "truth_status",
        "lifecycle_stage",
        "review_status",
        "evidence_facts",
        "evidence_obligations",
        "counterevidence_dispositions",
        "route",
        "card_candidate_allowed",
        "candidate_only",
        "accepted_for_teaching",
        "publication_side_effect",
        "publication_receipt_ids",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)

    schema_version = require_string(item["schema_version"], "%s.schema_version" % path)
    if schema_version != REVISION_SCHEMA_VERSION:
        fail(
            "schema_version",
            "%s.schema_version" % path,
            "must equal %s" % REVISION_SCHEMA_VERSION,
        )
    revision = _positive_integer(item["revision"], "%s.revision" % path)
    previous_digest = _optional_digest(
        item["previous_revision_digest"], "%s.previous_revision_digest" % path
    )
    if revision == 1 and previous_digest is not None:
        fail(
            "revision_chain",
            "%s.previous_revision_digest" % path,
            "the first revision must not name a predecessor",
        )
    if revision > 1 and previous_digest is None:
        fail(
            "revision_chain",
            "%s.previous_revision_digest" % path,
            "later revisions must name the exact predecessor digest",
        )

    source = _supported_language(item["source_language"], "%s.source_language" % path)
    target = _supported_language(item["target_language"], "%s.target_language" % path)
    if source == target:
        fail("directed_pair", path, "source and target languages must differ")
    sense = _validate_source_sense(item["source_lexical_sense"], "%s.source_lexical_sense" % path)
    if sense["language"] != source:
        fail(
            "sense_language",
            "%s.source_lexical_sense.language" % path,
            "must equal source_language",
        )
    scope_id = require_string(item["scope_id"], "%s.scope_id" % path)
    expected_opportunity_id = make_opportunity_id(source, target, sense, scope_id)
    opportunity_id = require_string(item["opportunity_id"], "%s.opportunity_id" % path)
    if opportunity_id != expected_opportunity_id:
        fail(
            "opportunity_identity",
            "%s.opportunity_id" % path,
            "must bind the exact directed pair and source-sense version",
        )

    realization = require_string(item["target_realization"], "%s.target_realization" % path)
    if realization not in TARGET_REALIZATIONS:
        fail(
            "target_realization",
            "%s.target_realization" % path,
            "has an unsupported realization label",
        )
    truth_status = require_string(item["truth_status"], "%s.truth_status" % path)
    if truth_status not in TRUTH_STATES:
        fail("truth_status", "%s.truth_status" % path, "has an unsupported truth state")
    stage = require_string(item["lifecycle_stage"], "%s.lifecycle_stage" % path)
    if stage not in LIFECYCLE_STAGES:
        fail("lifecycle_stage", "%s.lifecycle_stage" % path, "has an unsupported lifecycle stage")
    if revision == 1 and stage != "seeded":
        fail("lifecycle_stage", "%s.lifecycle_stage" % path, "the first revision must be seeded")
    review_status = require_string(item["review_status"], "%s.review_status" % path)
    if review_status not in REVIEW_STATES:
        fail("review_status", "%s.review_status" % path, "has an unsupported review state")

    facts = [
        _validate_evidence_fact(raw, "%s.evidence_facts[%d]" % (path, index))
        for index, raw in enumerate(require_list(item["evidence_facts"], "%s.evidence_facts" % path))
    ]
    evidence_ids = [fact["evidence_id"] for fact in facts]
    if len(evidence_ids) != len(set(evidence_ids)):
        fail("unique", "%s.evidence_facts" % path, "must not repeat evidence_id")
    facts.sort(key=lambda fact: fact["evidence_id"])
    for fact in facts:
        if fact["opportunity_id"] != opportunity_id:
            fail(
                "evidence_scope",
                "%s.evidence_facts" % path,
                "evidence fact %s belongs to a different opportunity"
                % fact["evidence_id"],
            )
        if fact["scope_id"] != scope_id:
            fail(
                "evidence_scope",
                "%s.evidence_facts" % path,
                "evidence fact %s belongs to a different scope"
                % fact["evidence_id"],
            )

    obligations = sorted(
        require_unique_strings(item["evidence_obligations"], "%s.evidence_obligations" % path)
    )
    counterevidence_dispositions = _validate_counterevidence_dispositions(
        item["counterevidence_dispositions"],
        facts,
        "%s.counterevidence_dispositions" % path,
    )
    receipt_ids = sorted(
        require_unique_strings(item["publication_receipt_ids"], "%s.publication_receipt_ids" % path)
    )

    route = require_string(item["route"], "%s.route" % path)
    if route not in ROUTES:
        fail("route", "%s.route" % path, "has an unsupported route")
    expected_route = _expected_route(stage, truth_status)
    if route != expected_route:
        fail("route", "%s.route" % path, "must equal %s" % expected_route)

    card_candidate_allowed = stage in {"candidate_drafting", "publication"}
    _exact_bool(
        item["card_candidate_allowed"],
        card_candidate_allowed,
        "%s.card_candidate_allowed" % path,
    )
    _exact_bool(item["candidate_only"], True, "%s.candidate_only" % path)
    _exact_bool(item["accepted_for_teaching"], False, "%s.accepted_for_teaching" % path)
    _exact_bool(item["publication_side_effect"], False, "%s.publication_side_effect" % path)

    if realization == "resource_gap" and truth_status != "resource_gap":
        fail(
            "resource_gap",
            "%s.truth_status" % path,
            "resource_gap realization requires resource_gap truth",
        )
    if truth_status == "resource_gap":
        if realization != "resource_gap":
            fail(
                "resource_gap",
                "%s.target_realization" % path,
                "resource_gap truth must retain resource_gap realization",
            )
        if not obligations:
            fail(
                "data_repair",
                "%s.evidence_obligations" % path,
                "resource gaps must name a data-repair obligation",
            )
        if stage in {"candidate_drafting", "publication"}:
            fail(
                "data_repair",
                "%s.lifecycle_stage" % path,
                "resource gaps cannot enter Card or publication stages",
            )
    if truth_status == "mapping_gap_candidate" and not obligations:
        fail(
            "evidence_obligation",
            "%s.evidence_obligations" % path,
            "mapping candidates must retain a missing-evidence obligation",
        )
    if realization == "no_evidence":
        if truth_status != "mapping_gap_candidate" or not obligations:
            fail(
                "no_evidence",
                "%s.target_realization" % path,
                "no_evidence must remain an obligated mapping candidate",
            )

    if truth_status == "lexical_gap_hypothesis":
        if realization != "free_paraphrase":
            fail(
                "lexical_gap_gate",
                "%s.target_realization" % path,
                "must be free_paraphrase",
            )
        if obligations:
            fail(
                "lexical_gap_gate",
                "%s.evidence_obligations" % path,
                "must have no unresolved evidence obligations",
            )
        if review_status not in {"bilingual_review_required", "adjudication_required"}:
            fail(
                "review_state",
                "%s.review_status" % path,
                "a lexical-gap hypothesis remains review-required",
            )
        _validate_independent_corroboration(
            facts, realization, "%s.evidence_facts" % path
        )

    if truth_status == "reviewed_expression_opportunity":
        if review_status != "bilingual_reviewed_candidate":
            fail(
                "review_state",
                "%s.review_status" % path,
                "a reviewed opportunity must retain reviewed-candidate truth",
            )
        _validate_independent_corroboration(
            facts, realization, "%s.evidence_facts" % path
        )
        review_facts = [
            fact
            for fact in _evidence_by_kind(facts, "bilingual_review")
            if fact["target_realization"] == realization
        ]
        if not _has_support(review_facts, "review_decision"):
            fail(
                "review_state",
                "%s.evidence_facts" % path,
                "reviewed truth requires attributed bilingual-review evidence",
            )
    elif review_status == "bilingual_reviewed_candidate":
        fail(
            "review_state",
            "%s.review_status" % path,
            "reviewed-candidate status requires reviewed_expression_opportunity truth",
        )

    if stage == "seeded" and truth_status == "reviewed_expression_opportunity":
        fail(
            "lifecycle_stage",
            "%s.lifecycle_stage" % path,
            "reviewed truth cannot originate in the seeded stage",
        )
    if card_candidate_allowed:
        if truth_status != "reviewed_expression_opportunity":
            fail(
                "candidate_gate",
                "%s.truth_status" % path,
                "Card and publication stages require reviewed candidate truth",
            )
        if realization in {"no_evidence", "resource_gap"}:
            fail(
                "candidate_gate",
                "%s.target_realization" % path,
                "evidence-state labels cannot become learning Cards",
            )
        if obligations:
            fail(
                "candidate_gate",
                "%s.evidence_obligations" % path,
                "Card and publication stages require zero unresolved obligations",
            )
        blocking_dispositions = [
            disposition
            for disposition in counterevidence_dispositions
            if disposition["status"] != "adjudicated_nonblocking"
        ]
        if blocking_dispositions:
            fail(
                "candidate_gate",
                "%s.counterevidence_dispositions" % path,
                "every counterevidence fact requires a nonblocking reviewed disposition",
            )
    if stage == "publication" and not receipt_ids:
        fail(
            "publication_gate",
            "%s.publication_receipt_ids" % path,
            "publication requires an external governed receipt",
        )
    if stage != "publication" and receipt_ids:
        fail(
            "publication_gate",
            "%s.publication_receipt_ids" % path,
            "publication receipts may appear in publication revisions only",
        )

    return {
        "schema_version": REVISION_SCHEMA_VERSION,
        "opportunity_id": opportunity_id,
        "decision_id": require_string(item["decision_id"], "%s.decision_id" % path),
        "revision": revision,
        "previous_revision_digest": previous_digest,
        "source_language": source,
        "target_language": target,
        "source_lexical_sense": sense,
        "scope_id": scope_id,
        "target_realization": realization,
        "truth_status": truth_status,
        "lifecycle_stage": stage,
        "review_status": review_status,
        "evidence_facts": facts,
        "evidence_obligations": obligations,
        "counterevidence_dispositions": counterevidence_dispositions,
        "route": route,
        "card_candidate_allowed": card_candidate_allowed,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_side_effect": False,
        "publication_receipt_ids": receipt_ids,
        "extensions": validate_extensions(item["extensions"], "%s.extensions" % path),
    }


def opportunity_revision_digest(value: Any) -> str:
    """Hash the normalized complete revision for append-only ancestry."""

    normalized = validate_opportunity_revision(value)
    return hashlib.sha256(_canonical_json(normalized)).hexdigest()


def validate_opportunity_history(value: Any, path: str = "$") -> List[Dict[str, Any]]:
    """Validate a complete hash-linked history without changing any revision."""

    raw_history = require_list(value, path)
    if not raw_history:
        fail("min_items", path, "must contain at least one decision revision")
    history = [
        validate_opportunity_revision(raw, "%s[%d]" % (path, index))
        for index, raw in enumerate(raw_history)
    ]
    first = history[0]
    if first["revision"] != 1 or first["lifecycle_stage"] != "seeded":
        fail("revision_chain", path, "history must begin with seeded revision 1")

    decision_ids = set()
    seen_evidence: Dict[str, Mapping[str, Any]] = {}
    seen_receipts = set()
    identity = (
        first["opportunity_id"],
        first["source_language"],
        first["target_language"],
        first["source_lexical_sense"],
        first["scope_id"],
    )

    for index, revision in enumerate(history):
        revision_path = "%s[%d]" % (path, index)
        current_identity = (
            revision["opportunity_id"],
            revision["source_language"],
            revision["target_language"],
            revision["source_lexical_sense"],
            revision["scope_id"],
        )
        if current_identity != identity:
            fail(
                "opportunity_identity",
                revision_path,
                "history cannot replace direction, source-sense, or scope identity",
            )
        if revision["decision_id"] in decision_ids:
            fail("decision_replay", "%s.decision_id" % revision_path, "must be unique in history")
        decision_ids.add(revision["decision_id"])

        current_facts = {fact["evidence_id"]: fact for fact in revision["evidence_facts"]}
        missing_facts = sorted(set(seen_evidence) - set(current_facts))
        if missing_facts:
            fail(
                "evidence_overwrite",
                "%s.evidence_facts" % revision_path,
                "cannot remove prior evidence facts: %s" % ", ".join(missing_facts),
            )
        for evidence_id, prior_fact in seen_evidence.items():
            if current_facts[evidence_id] != prior_fact:
                fail(
                    "evidence_overwrite",
                    "%s.evidence_facts" % revision_path,
                    "cannot rewrite evidence fact %s" % evidence_id,
                )
        seen_evidence.update(current_facts)

        current_receipts = set(revision["publication_receipt_ids"])
        replayed_receipts = sorted(seen_receipts.intersection(current_receipts))
        if replayed_receipts:
            fail(
                "publication_replay",
                "%s.publication_receipt_ids" % revision_path,
                "cannot replay governed receipts: %s" % ", ".join(replayed_receipts),
            )
        seen_receipts.update(current_receipts)

        if index == 0:
            continue
        previous = history[index - 1]
        if revision["revision"] != previous["revision"] + 1:
            fail(
                "revision_chain",
                "%s.revision" % revision_path,
                "must increment the predecessor revision by one",
            )
        predecessor_digest = opportunity_revision_digest(previous)
        if revision["previous_revision_digest"] != predecessor_digest:
            fail(
                "revision_chain",
                "%s.previous_revision_digest" % revision_path,
                "does not match the exact predecessor revision",
            )
        allowed = _ALLOWED_TRANSITIONS[previous["lifecycle_stage"]]
        if revision["lifecycle_stage"] not in allowed:
            fail(
                "lifecycle_transition",
                "%s.lifecycle_stage" % revision_path,
                "cannot follow %s" % previous["lifecycle_stage"],
            )

    return copy.deepcopy(history)


def taxonomy_fixture() -> Dict[str, Any]:
    """Return the frozen machine-readable taxonomy, detached from constants."""

    return {
        "schema_version": TAXONOMY_SCHEMA_VERSION,
        "truth_status": "synthetic_contract_fixture_not_linguistic_evidence",
        "languages": list(SUPPORTED_LANGUAGES),
        "opportunity_identity_fields": [
            "source_language",
            "target_language",
            "source_lexical_sense.lexical_sense_id",
            "source_lexical_sense.version",
            "source_lexical_sense.part_of_speech",
            "scope_id",
        ],
        "directed_pairs": [
            {"source_language": source, "target_language": target}
            for source, target in DIRECTED_LANGUAGE_PAIRS
        ],
        "target_realizations": [
            {"label": label, "family": REALIZATION_FAMILIES[label]}
            for label in TARGET_REALIZATIONS
        ],
        "truth_states": list(TRUTH_STATES),
        "review_states": list(REVIEW_STATES),
        "lifecycle_stages": list(LIFECYCLE_STAGES),
        "lifecycle_transitions": {
            stage: sorted(next_stages)
            for stage, next_stages in _ALLOWED_TRANSITIONS.items()
        },
        "routes": list(ROUTES),
        "evidence_kinds": list(EVIDENCE_KINDS),
        "evidence_supports": list(EVIDENCE_SUPPORTS),
        "wikidict_evidence_kinds": sorted(WIKIDICT_EVIDENCE_KINDS),
        "counterevidence_statuses": list(COUNTEREVIDENCE_STATUSES),
    }


def direction_identity_examples() -> List[Dict[str, str]]:
    """Return one deterministic, truth-bounded sense identity per direction."""

    examples = []
    for source, target in DIRECTED_LANGUAGE_PAIRS:
        sense = {
            "lexical_sense_id": "fixture:sense:%s:001" % source,
            "version": "fixture-v1",
            "language": source,
            "part_of_speech": "fixture-pos",
        }
        scope_id = "fixture:scope:general"
        examples.append(
            {
                "source_language": source,
                "target_language": target,
                "source_lexical_sense_id": sense["lexical_sense_id"],
                "source_lexical_sense_version": sense["version"],
                "scope_id": scope_id,
                "opportunity_id": make_opportunity_id(source, target, sense, scope_id),
                "truth_status": "synthetic_identity_example_not_linguistic_evidence",
            }
        )
    return examples


__all__ = [
    "COUNTEREVIDENCE_STATUSES",
    "DIRECTED_LANGUAGE_PAIRS",
    "EVIDENCE_KINDS",
    "EVIDENCE_SUPPORTS",
    "LIFECYCLE_STAGES",
    "REALIZATION_FAMILIES",
    "REVISION_SCHEMA_VERSION",
    "REVIEW_STATES",
    "ROUTES",
    "SUPPORTED_LANGUAGES",
    "TARGET_REALIZATIONS",
    "TAXONOMY_SCHEMA_VERSION",
    "TRUTH_STATES",
    "WIKIDICT_EVIDENCE_KINDS",
    "direction_identity_examples",
    "make_opportunity_id",
    "opportunity_revision_digest",
    "taxonomy_fixture",
    "validate_opportunity_history",
    "validate_opportunity_revision",
]
