"""Fail-closed expression-opportunity marking and proposal-only Card forging.

The forge deliberately stops one authority boundary before a Hapa Card.  It
can inspect whether an opportunity is ready for a curator mark and, after an
append-only ``mark_card_candidate`` decision, deterministically assemble
reviewable proposal artifacts.  It cannot publish, accept teaching knowledge,
or fill missing linguistic content with generated prose.

All generated domain objects pass the existing Card, meaning-graph, Claim, and
candidate-brief validators.  Their proposal status is explicit and immutable
in the returned receipt; persistence remains the responsibility of the shared
service and existing governance paths.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .contracts import ContractError, identity_fixture, validate_extensions
from .data_contracts import (
    CARD_REVIEW_REQUIREMENTS,
    validate_card_candidate_brief,
    validate_expression_opportunity,
)
from .domain.cards import derive_quality, validate_card_manifest
from .domain.claims import validate_claim
from .domain.meaning import validate_meaning_graph
from .opportunity_evaluation import (
    OpportunityEvaluationError,
    validate_value_score,
)
from .opportunity_registry import (
    OpportunityRegistryError,
    validate_triage_action,
)


MARKER_SCHEMA = "hapa.language.card-opportunity-marker.v1"
FORGE_SCHEMA = "hapa.language.card-candidate-forge.v1"
CONTENT_SCHEMA = "hapa.language.card-forge-content.v1"

GATE_ORDER: Tuple[str, ...] = (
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
)

TEACHING_FOCI = frozenset({"expression_relation", "register_choice"})

# The board contract names mechanics, not new Card types.  Each mechanic maps
# onto one of the existing nine Hapa Card types.
REALIZATION_MECHANICS: Mapping[str, Tuple[str, str, str]] = {
    "free_paraphrase": ("bridge", "expression-compression", "expression"),
    "broader": ("contrast", "contrast", "expression"),
    "narrower": ("contrast", "contrast", "expression"),
    "target_colexifies_senses": ("contrast", "contrast", "expression"),
    "lexicalized_mwe": ("construction", "phrase", "expression"),
    "productive_morphology_or_grammar": (
        "construction",
        "construction",
        "construction",
    ),
    "culture_referential_lacuna": ("concept", "context", "cultural_practice"),
}

REGISTER_MECHANIC: Tuple[str, str, str] = (
    "pragmatic",
    "usage-choice",
    "register",
)

_CONTENT_FIELDS = frozenset(
    {
        "schema_version",
        "teaching_focus",
        "source_expression",
        "target_expression",
        "exact_sense_id",
        "sense_definition",
        "natural_explanation",
        "pronunciation",
        "context",
        "register",
        "evidence_ids",
        "source_ids",
        "review_requirements",
        "author",
        "scope",
        "extensions",
    }
)

_SCOPE_FIELDS = frozenset(
    {
        "regions",
        "communities",
        "age_groups",
        "registers",
        "interaction_contexts",
        "media",
        "time",
    }
)


class CardForgeError(ValueError):
    """Stable validation failure at the proposal-only Card boundary."""

    def __init__(self, code: str, path: str, message: str) -> None:
        self.code = code
        self.path = path
        self.message = message
        super().__init__("%s at %s: %s" % (code, path, message))

    def as_dict(self) -> Dict[str, str]:
        return {"code": self.code, "path": self.path, "message": self.message}


def _fail(code: str, path: str, message: str) -> None:
    raise CardForgeError(code, path, message)


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise CardForgeError(
            "canonical_json",
            "$",
            "must contain only finite UTF-8 JSON values",
        ) from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("type", path, "must be an object")
    return value


def _closed(value: Mapping[str, Any], allowed: Iterable[str], path: str) -> None:
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        _fail("unknown_field", path, "unknown fields: %s" % ", ".join(unknown))


def _optional_text(value: Any, path: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        _fail("text", path, "must be null or non-empty text without NUL")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError as exc:
        raise CardForgeError("utf8", path, "must be valid UTF-8") from exc
    return value


def _optional_boolean(value: Any, path: str) -> Optional[bool]:
    if value is None:
        return None
    if not isinstance(value, bool):
        _fail("boolean", path, "must be null or boolean")
    return value


def _strings(value: Any, path: str) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        _fail("array", path, "must be an array")
    result: List[str] = []
    for index, raw in enumerate(value):
        item = _optional_text(raw, "%s[%d]" % (path, index))
        if item is None:
            _fail("text", "%s[%d]" % (path, index), "must be non-empty text")
        result.append(item)
    if len(result) != len(set(result)):
        _fail("unique", path, "must not contain duplicates")
    return sorted(result)


def _extensions(value: Any, path: str) -> Dict[str, Any]:
    try:
        return validate_extensions({} if value is None else value, path)
    except ContractError as exc:
        raise CardForgeError(exc.code, exc.path, exc.message) from exc


def _normalize_pronunciation(value: Any) -> Dict[str, Any]:
    item = _mapping({} if value is None else value, "$.content.pronunciation")
    fields = {"relevant", "value", "system", "evidence_ids"}
    _closed(item, fields, "$.content.pronunciation")
    return {
        "relevant": _optional_boolean(
            item.get("relevant"), "$.content.pronunciation.relevant"
        ),
        "value": _optional_text(item.get("value"), "$.content.pronunciation.value"),
        "system": _optional_text(item.get("system"), "$.content.pronunciation.system"),
        "evidence_ids": _strings(
            item.get("evidence_ids"), "$.content.pronunciation.evidence_ids"
        ),
    }


def _normalize_context(value: Any) -> Dict[str, Any]:
    item = _mapping({} if value is None else value, "$.content.context")
    fields = {"text", "language", "source_id", "evidence_id", "rights_cleared"}
    _closed(item, fields, "$.content.context")
    return {
        "text": _optional_text(item.get("text"), "$.content.context.text"),
        "language": _optional_text(
            item.get("language"), "$.content.context.language"
        ),
        "source_id": _optional_text(
            item.get("source_id"), "$.content.context.source_id"
        ),
        "evidence_id": _optional_text(
            item.get("evidence_id"), "$.content.context.evidence_id"
        ),
        "rights_cleared": _optional_boolean(
            item.get("rights_cleared"), "$.content.context.rights_cleared"
        ),
    }


def _normalize_register(value: Any) -> Dict[str, Any]:
    item = _mapping({} if value is None else value, "$.content.register")
    fields = {"label", "scope_note", "evidence_ids"}
    _closed(item, fields, "$.content.register")
    return {
        "label": _optional_text(item.get("label"), "$.content.register.label"),
        "scope_note": _optional_text(
            item.get("scope_note"), "$.content.register.scope_note"
        ),
        "evidence_ids": _strings(
            item.get("evidence_ids"), "$.content.register.evidence_ids"
        ),
    }


def _normalize_author(value: Any) -> Dict[str, Any]:
    item = _mapping({} if value is None else value, "$.content.author")
    fields = {"actor_id", "roles"}
    _closed(item, fields, "$.content.author")
    return {
        "actor_id": _optional_text(item.get("actor_id"), "$.content.author.actor_id"),
        "roles": _strings(item.get("roles"), "$.content.author.roles"),
    }


def _normalize_scope(value: Any) -> Dict[str, Any]:
    item = _mapping({} if value is None else value, "$.content.scope")
    _closed(item, _SCOPE_FIELDS, "$.content.scope")
    time_value = item.get("time")
    if time_value is None:
        normalized_time: Dict[str, Any] = {}
    else:
        normalized_time = copy.deepcopy(dict(_mapping(time_value, "$.content.scope.time")))
        _canonical_json(normalized_time)
    return {
        "regions": _strings(item.get("regions"), "$.content.scope.regions"),
        "communities": _strings(
            item.get("communities"), "$.content.scope.communities"
        ),
        "age_groups": _strings(item.get("age_groups"), "$.content.scope.age_groups"),
        "registers": _strings(item.get("registers"), "$.content.scope.registers"),
        "interaction_contexts": _strings(
            item.get("interaction_contexts"),
            "$.content.scope.interaction_contexts",
        ),
        "media": _strings(item.get("media"), "$.content.scope.media"),
        "time": normalized_time,
    }


def normalize_forge_content(value: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Normalize partial human-supplied content without inventing missing text.

    Missing fields remain ``None``, empty arrays, or an empty scope object so
    the marker can report them as typed obligations.  Unknown fields fail
    closed instead of being silently copied into a proposal.
    """

    item = _mapping({} if value is None else value, "$.content")
    _closed(item, _CONTENT_FIELDS, "$.content")
    schema = item.get("schema_version", CONTENT_SCHEMA)
    if schema != CONTENT_SCHEMA:
        _fail("schema_version", "$.content.schema_version", "unsupported schema")
    focus = _optional_text(item.get("teaching_focus"), "$.content.teaching_focus")
    if focus is not None and focus not in TEACHING_FOCI:
        _fail(
            "teaching_focus",
            "$.content.teaching_focus",
            "must be expression_relation or register_choice",
        )
    reviews = _strings(
        item.get("review_requirements"), "$.content.review_requirements"
    )
    unsupported = sorted(set(reviews) - set(CARD_REVIEW_REQUIREMENTS))
    if unsupported:
        _fail(
            "review_requirement",
            "$.content.review_requirements",
            "unsupported requirements: %s" % ", ".join(unsupported),
        )
    return {
        "schema_version": CONTENT_SCHEMA,
        "teaching_focus": focus,
        "source_expression": _optional_text(
            item.get("source_expression"), "$.content.source_expression"
        ),
        "target_expression": _optional_text(
            item.get("target_expression"), "$.content.target_expression"
        ),
        "exact_sense_id": _optional_text(
            item.get("exact_sense_id"), "$.content.exact_sense_id"
        ),
        "sense_definition": _optional_text(
            item.get("sense_definition"), "$.content.sense_definition"
        ),
        "natural_explanation": _optional_text(
            item.get("natural_explanation"), "$.content.natural_explanation"
        ),
        "pronunciation": _normalize_pronunciation(item.get("pronunciation")),
        "context": _normalize_context(item.get("context")),
        "register": _normalize_register(item.get("register")),
        "evidence_ids": _strings(item.get("evidence_ids"), "$.content.evidence_ids"),
        "source_ids": _strings(item.get("source_ids"), "$.content.source_ids"),
        "review_requirements": reviews,
        "author": _normalize_author(item.get("author")),
        "scope": _normalize_scope(item.get("scope")),
        "extensions": _extensions(item.get("extensions"), "$.content.extensions"),
    }


def _mechanic_for(
    opportunity: Mapping[str, Any], content: Mapping[str, Any]
) -> Optional[Tuple[str, str, str]]:
    if content["teaching_focus"] == "register_choice":
        return REGISTER_MECHANIC
    if content["teaching_focus"] != "expression_relation":
        return None
    return REALIZATION_MECHANICS.get(str(opportunity["target_realization"]))


def _append_reason(
    gates: Dict[str, List[str]],
    gate: str,
    code: str,
    missing: Optional[List[str]] = None,
    field: Optional[str] = None,
) -> None:
    gates[gate].append(code)
    if missing is not None and field is not None:
        missing.append(field)


def _normalize_opportunity(value: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        normalized = validate_expression_opportunity(value)
    except ContractError as exc:
        raise CardForgeError(
            "opportunity_invalid", exc.path, "%s: %s" % (exc.code, exc.message)
        ) from exc
    # Sets are ordered canonically at this boundary so semantically identical
    # requests yield the same marker and proposal IDs.
    for field in (
        "snapshot_ids",
        "signal_ids",
        "lexical_evidence_ids",
        "usage_evidence_ids",
        "counterevidence_ids",
        "evidence_obligations",
    ):
        normalized[field] = sorted(normalized[field])
    return normalized


def _normalize_score(value: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        return validate_value_score(value)
    except OpportunityEvaluationError as exc:
        raise CardForgeError(
            "value_score_invalid", exc.path, "%s: %s" % (exc.code, str(exc))
        ) from exc


def _normalize_action(value: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    try:
        return validate_triage_action(value)
    except OpportunityRegistryError as exc:
        raise CardForgeError(
            "triage_action_invalid", "$.triage_action", "%s: %s" % (exc.code, str(exc))
        ) from exc


def inspect_card_opportunity(
    opportunity: Mapping[str, Any],
    value_score: Mapping[str, Any],
    *,
    triage_action: Optional[Mapping[str, Any]] = None,
    content: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Return a deterministic, typed gate report for Card-candidate marking.

    ``marking_allowed`` intentionally excludes the append-only marker-action
    gate; it tells a caller that it is safe to ask a curator to record that
    action.  ``drafting_allowed`` additionally requires the exact validated
    ``mark_card_candidate`` action and is the only state the forge accepts.
    """

    normalized_opportunity = _normalize_opportunity(opportunity)
    normalized_score = _normalize_score(value_score)
    normalized_action = _normalize_action(triage_action)
    normalized_content = normalize_forge_content(content)

    gates: Dict[str, List[str]] = {name: [] for name in GATE_ORDER}
    missing: List[str] = []
    hard_gates = normalized_score["hard_gates"]
    context = normalized_content["context"]
    pronunciation = normalized_content["pronunciation"]
    register = normalized_content["register"]
    scope = normalized_content["scope"]

    # Rights are a source-level hard gate and a context-level license gate.
    if not hard_gates["rights_cleared"]:
        _append_reason(gates, "rights", "card_forge.rights.score_not_cleared")
    if context["rights_cleared"] is None:
        _append_reason(
            gates,
            "rights",
            "card_forge.rights.context_status_required",
            missing,
            "context.rights_cleared",
        )
    elif context["rights_cleared"] is False:
        _append_reason(gates, "rights", "card_forge.rights.context_not_cleared")
    if context["source_id"] is None:
        _append_reason(
            gates,
            "rights",
            "card_forge.rights.context_source_required",
            missing,
            "context.source_id",
        )
    if not normalized_content["source_ids"]:
        _append_reason(
            gates,
            "rights",
            "card_forge.rights.source_ids_required",
            missing,
            "source_ids",
        )
    elif context["source_id"] is not None and context["source_id"] not in set(
        normalized_content["source_ids"]
    ):
        _append_reason(gates, "rights", "card_forge.rights.context_source_unbound")

    # Integrity binds the independently validated opportunity and score.
    if not hard_gates["provenance_verified"]:
        _append_reason(gates, "integrity", "card_forge.integrity.provenance_unverified")
    if not hard_gates["integrity_verified"]:
        _append_reason(gates, "integrity", "card_forge.integrity.source_unverified")
    if normalized_score["opportunity_id"] != normalized_opportunity["opportunity_id"]:
        _append_reason(gates, "integrity", "card_forge.integrity.opportunity_mismatch")
    if (
        normalized_score["source_language"]
        != normalized_opportunity["source_language"]
        or normalized_score["target_language"]
        != normalized_opportunity["target_language"]
    ):
        _append_reason(gates, "integrity", "card_forge.integrity.directed_pair_mismatch")
    if normalized_score["truth_status"] != normalized_opportunity["truth_status"]:
        _append_reason(gates, "integrity", "card_forge.integrity.truth_status_mismatch")
    if normalized_score["review_status"] != normalized_opportunity["review_status"]:
        _append_reason(gates, "integrity", "card_forge.integrity.review_status_mismatch")

    # A source-sense anchor is mandatory and exact; text is supplied by a
    # human/source adapter rather than guessed from an identifier.
    if normalized_content["exact_sense_id"] is None:
        _append_reason(
            gates,
            "sense",
            "card_forge.sense.exact_sense_id_required",
            missing,
            "exact_sense_id",
        )
    elif (
        normalized_content["exact_sense_id"]
        != normalized_opportunity["source_lexical_sense_id"]
    ):
        _append_reason(gates, "sense", "card_forge.sense.exact_sense_mismatch")
    if normalized_content["source_expression"] is None:
        _append_reason(
            gates,
            "sense",
            "card_forge.sense.source_expression_required",
            missing,
            "source_expression",
        )
    if normalized_content["sense_definition"] is None:
        _append_reason(
            gates,
            "sense",
            "card_forge.sense.definition_required",
            missing,
            "sense_definition",
        )

    lexical = set(normalized_opportunity["lexical_evidence_ids"])
    usage = set(normalized_opportunity["usage_evidence_ids"])
    counter = set(normalized_opportunity["counterevidence_ids"])
    supplied_evidence = set(normalized_content["evidence_ids"])
    if not lexical:
        _append_reason(gates, "evidence", "card_forge.evidence.lexical_required")
    if not usage:
        _append_reason(gates, "evidence", "card_forge.evidence.usage_required")
    if lexical.intersection(usage):
        _append_reason(gates, "evidence", "card_forge.evidence.channels_not_independent")
    if not supplied_evidence:
        _append_reason(
            gates,
            "evidence",
            "card_forge.evidence.content_evidence_required",
            missing,
            "evidence_ids",
        )
    core_evidence = lexical | usage | counter
    if not core_evidence.issubset(supplied_evidence):
        _append_reason(gates, "evidence", "card_forge.evidence.opportunity_evidence_unbound")
    if context["evidence_id"] is None:
        _append_reason(
            gates,
            "evidence",
            "card_forge.evidence.context_evidence_required",
            missing,
            "context.evidence_id",
        )
    elif context["evidence_id"] not in supplied_evidence:
        _append_reason(gates, "evidence", "card_forge.evidence.context_evidence_unbound")
    if not register["evidence_ids"]:
        _append_reason(
            gates,
            "evidence",
            "card_forge.evidence.register_evidence_required",
            missing,
            "register.evidence_ids",
        )
    elif not set(register["evidence_ids"]).issubset(supplied_evidence):
        _append_reason(gates, "evidence", "card_forge.evidence.register_evidence_unbound")
    if pronunciation["relevant"] is True:
        if not pronunciation["evidence_ids"]:
            _append_reason(
                gates,
                "evidence",
                "card_forge.evidence.pronunciation_evidence_required",
                missing,
                "pronunciation.evidence_ids",
            )
        elif not set(pronunciation["evidence_ids"]).issubset(supplied_evidence):
            _append_reason(
                gates,
                "evidence",
                "card_forge.evidence.pronunciation_evidence_unbound",
            )
    if normalized_score["blocking_counterevidence"]:
        _append_reason(gates, "evidence", "card_forge.evidence.blocking_counterevidence")

    if normalized_score["calibration_status"] != "pair_calibrated":
        _append_reason(
            gates,
            "calibration",
            "card_forge.calibration.pair_uncalibrated",
        )

    if normalized_opportunity["truth_status"] != "reviewed_expression_opportunity":
        _append_reason(gates, "review", "card_forge.review.reviewed_truth_required")
    if normalized_opportunity["review_status"] != "bilingual_reviewed_candidate":
        _append_reason(gates, "review", "card_forge.review.bilingual_review_required")
    required_reviews = {
        "bilingual_review",
        "teaching_curator_review",
        "natural_context_review",
    }
    if normalized_opportunity["target_realization"] == "culture_referential_lacuna":
        required_reviews.add("community_scope_review")
    if pronunciation["relevant"] is True:
        required_reviews.add("pronunciation_review")
    missing_reviews = sorted(
        required_reviews - set(normalized_content["review_requirements"])
    )
    for review in missing_reviews:
        _append_reason(
            gates,
            "review",
            "card_forge.review.requirement_missing.%s" % review,
            missing,
            "review_requirements.%s" % review,
        )

    if not normalized_score["rank_eligible"]:
        _append_reason(gates, "value", "card_forge.value.rank_ineligible")
    if normalized_score["total_basis_points"] <= 0:
        _append_reason(gates, "value", "card_forge.value.nonzero_value_required")
    if normalized_score["components"]["card_readiness"] <= 0:
        _append_reason(gates, "value", "card_forge.value.card_readiness_required")
    if hard_gates["duplicate_of"] is not None:
        _append_reason(gates, "value", "card_forge.value.duplicate_candidate")
    if hard_gates["superseded_by"] is not None:
        _append_reason(gates, "value", "card_forge.value.superseded_candidate")

    mechanic = _mechanic_for(normalized_opportunity, normalized_content)
    if normalized_content["teaching_focus"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.teaching_focus_required",
            missing,
            "teaching_focus",
        )
    elif mechanic is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.target_realization_not_mapped",
        )
    if normalized_content["target_expression"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.target_expression_required",
            missing,
            "target_expression",
        )
    if normalized_content["natural_explanation"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.natural_explanation_required",
            missing,
            "natural_explanation",
        )
    if context["text"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.context_text_required",
            missing,
            "context.text",
        )
    if context["language"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.context_language_required",
            missing,
            "context.language",
        )
    elif context["language"] != normalized_opportunity["target_language"]:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.context_language_mismatch",
        )
    if register["label"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.register_required",
            missing,
            "register.label",
        )
    if register["scope_note"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.register_scope_required",
            missing,
            "register.scope_note",
        )
    if pronunciation["relevant"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.pronunciation_relevance_required",
            missing,
            "pronunciation.relevant",
        )
    elif pronunciation["relevant"] is True:
        if pronunciation["value"] is None:
            _append_reason(
                gates,
                "card_readiness",
                "card_forge.card_readiness.pronunciation_value_required",
                missing,
                "pronunciation.value",
            )
        if pronunciation["system"] is None:
            _append_reason(
                gates,
                "card_readiness",
                "card_forge.card_readiness.pronunciation_system_required",
                missing,
                "pronunciation.system",
            )
    elif pronunciation["value"] is not None or pronunciation["system"] is not None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.irrelevant_pronunciation_must_be_empty",
        )
    if normalized_content["author"]["actor_id"] is None:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.author_required",
            missing,
            "author.actor_id",
        )
    if not normalized_content["author"]["roles"]:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.author_roles_required",
            missing,
            "author.roles",
        )
    for field in ("registers", "interaction_contexts", "media"):
        if not scope[field]:
            _append_reason(
                gates,
                "card_readiness",
                "card_forge.card_readiness.scope_%s_required" % field,
                missing,
                "scope.%s" % field,
            )
    if not scope["time"]:
        _append_reason(
            gates,
            "card_readiness",
            "card_forge.card_readiness.scope_time_required",
            missing,
            "scope.time",
        )

    if normalized_opportunity["evidence_obligations"]:
        _append_reason(
            gates,
            "obligations",
            "card_forge.obligations.opportunity_unresolved",
        )
    if normalized_score["evidence_obligations"]:
        _append_reason(gates, "obligations", "card_forge.obligations.score_unresolved")
    if sorted(normalized_score["evidence_obligations"]) != sorted(
        normalized_opportunity["evidence_obligations"]
    ):
        _append_reason(gates, "obligations", "card_forge.obligations.projection_mismatch")

    action_evidence_required = core_evidence | supplied_evidence
    if normalized_action is None:
        _append_reason(
            gates,
            "marker_action",
            "card_forge.marker_action.required",
        )
    else:
        if normalized_action["action"] != "mark_card_candidate":
            _append_reason(
                gates,
                "marker_action",
                "card_forge.marker_action.wrong_action",
            )
        if normalized_action["opportunity_id"] != normalized_opportunity["opportunity_id"]:
            _append_reason(
                gates,
                "marker_action",
                "card_forge.marker_action.opportunity_mismatch",
            )
        if not action_evidence_required.issubset(
            set(normalized_action["evidence_ids"])
        ):
            _append_reason(
                gates,
                "marker_action",
                "card_forge.marker_action.evidence_unbound",
            )

    # Resource debt has route precedence and can never become a candidate.
    resource_gap = (
        normalized_opportunity["truth_status"] == "resource_gap"
        or normalized_opportunity["target_realization"] == "resource_gap"
        or not hard_gates["resource_complete"]
        or normalized_score["route"] == "data_repair"
    )
    if resource_gap:
        if "card_forge.card_readiness.resource_gap" not in gates["card_readiness"]:
            gates["card_readiness"].append("card_forge.card_readiness.resource_gap")

    gate_results = {
        name: {
            "passed": not gates[name],
            "reason_codes": sorted(set(gates[name])),
        }
        for name in GATE_ORDER
    }
    core_gate_names = [name for name in GATE_ORDER if name != "marker_action"]
    marking_allowed = not resource_gap and all(
        gate_results[name]["passed"] for name in core_gate_names
    )
    drafting_allowed = marking_allowed and gate_results["marker_action"]["passed"]
    reason_codes = sorted(
        {code for result in gate_results.values() for code in result["reason_codes"]}
    )
    if resource_gap:
        route = "data_repair"
    elif marking_allowed and not drafting_allowed:
        route = "private_curator_marking"
    elif drafting_allowed:
        route = "card_candidate_drafting"
    elif not gate_results["rights"]["passed"] or not gate_results["integrity"]["passed"]:
        route = "hard_gate_review"
    elif not gate_results["sense"]["passed"] or not gate_results["evidence"]["passed"] or not gate_results["obligations"]["passed"]:
        route = "evidence_repair"
    elif not gate_results["calibration"]["passed"]:
        route = "calibration_review"
    elif not gate_results["review"]["passed"]:
        route = "bilingual_review"
    else:
        route = "candidate_design_review"

    if gate_results["rights"]["passed"]:
        rights_status = "verified_local_sources"
    elif (
        context["rights_cleared"] is False
        or hard_gates["rights_cleared"] is False
    ):
        rights_status = "blocked_missing_rights"
    else:
        rights_status = "review_required"

    input_basis = {
        "opportunity": normalized_opportunity,
        "value_score": normalized_score,
        "triage_action": normalized_action,
        "content": normalized_content,
    }
    marker_basis: Dict[str, Any] = {
        "schema_version": MARKER_SCHEMA,
        "opportunity_id": normalized_opportunity["opportunity_id"],
        "score_projection_id": "urn:hapa:language:opportunity-score:sha256:"
        + normalized_score["score_sha256"],
        "triage_action_id": None
        if normalized_action is None
        else normalized_action["action_id"],
        "proposed_card_type": None if mechanic is None else mechanic[0],
        "proposed_mechanic": None if mechanic is None else mechanic[1],
        "route": route,
        "rights_status": rights_status,
        "gate_results": gate_results,
        "reason_codes": reason_codes,
        "missing_content": sorted(set(missing)),
        "marking_allowed": marking_allowed,
        "drafting_allowed": drafting_allowed,
        "resource_gap": resource_gap,
        "input_sha256": _digest(input_basis),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "publication_side_effect": False,
    }
    marker_sha256 = _digest(marker_basis)
    marker = {
        **marker_basis,
        "marker_id": "urn:hapa:language:card-opportunity-marker:sha256:"
        + marker_sha256,
        "marker_sha256": marker_sha256,
    }
    return validate_card_opportunity_marker(marker)


def validate_card_opportunity_marker(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate the closed marker receipt and its deterministic digest."""

    item = dict(_mapping(value, "$"))
    fields = {
        "schema_version",
        "marker_id",
        "marker_sha256",
        "opportunity_id",
        "score_projection_id",
        "triage_action_id",
        "proposed_card_type",
        "proposed_mechanic",
        "route",
        "rights_status",
        "gate_results",
        "reason_codes",
        "missing_content",
        "marking_allowed",
        "drafting_allowed",
        "resource_gap",
        "input_sha256",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "publication_side_effect",
    }
    missing_fields = sorted(fields - set(item))
    if missing_fields:
        _fail("required", "$", "missing fields: %s" % ", ".join(missing_fields))
    _closed(item, fields, "$")
    if item["schema_version"] != MARKER_SCHEMA:
        _fail("schema_version", "$.schema_version", "unsupported marker schema")
    if item["candidate_only"] is not True:
        _fail("candidate_boundary", "$.candidate_only", "must be true")
    if item["accepted_for_teaching"] is not False:
        _fail("teaching_boundary", "$.accepted_for_teaching", "must be false")
    if item["publication_status"] != "not_published":
        _fail("publication_boundary", "$.publication_status", "must be not_published")
    if item["publication_side_effect"] is not False:
        _fail("publication_boundary", "$.publication_side_effect", "must be false")
    gate_results = _mapping(item["gate_results"], "$.gate_results")
    if set(gate_results) != set(GATE_ORDER):
        _fail("gate_set", "$.gate_results", "must contain the exact frozen gate set")
    normalized_gates: Dict[str, Dict[str, Any]] = {}
    all_reasons: List[str] = []
    for name in GATE_ORDER:
        gate = _mapping(gate_results[name], "$.gate_results.%s" % name)
        if set(gate) != {"passed", "reason_codes"}:
            _fail(
                "gate_contract",
                "$.gate_results.%s" % name,
                "must contain passed and reason_codes",
            )
        if not isinstance(gate["passed"], bool):
            _fail("boolean", "$.gate_results.%s.passed" % name, "must be boolean")
        reasons = _strings(
            gate["reason_codes"], "$.gate_results.%s.reason_codes" % name
        )
        if gate["passed"] != (not reasons):
            _fail(
                "gate_consistency",
                "$.gate_results.%s" % name,
                "passed must equal an empty reason-code set",
            )
        normalized_gates[name] = {"passed": gate["passed"], "reason_codes": reasons}
        all_reasons.extend(reasons)
    reasons = _strings(item["reason_codes"], "$.reason_codes")
    if reasons != sorted(set(all_reasons)):
        _fail("reason_set", "$.reason_codes", "must equal the union of gate reasons")
    if any(not reason.startswith("card_forge.") for reason in reasons):
        _fail("reason_code", "$.reason_codes", "must use the card_forge namespace")
    proposed_pair = (item["proposed_card_type"], item["proposed_mechanic"])
    allowed_pairs = {
        (card_type, mechanic)
        for card_type, mechanic, _target_kind in REALIZATION_MECHANICS.values()
    }
    allowed_pairs.add((REGISTER_MECHANIC[0], REGISTER_MECHANIC[1]))
    if proposed_pair != (None, None) and proposed_pair not in allowed_pairs:
        _fail(
            "mechanic_mapping",
            "$",
            "proposed Card type and mechanic must use the frozen mapping",
        )
    for field in ("opportunity_id", "score_projection_id"):
        if _optional_text(item[field], "$.%s" % field) is None:
            _fail("text", "$.%s" % field, "must be non-empty text")
    if not str(item["score_projection_id"]).startswith(
        "urn:hapa:language:opportunity-score:sha256:"
    ):
        _fail(
            "score_projection",
            "$.score_projection_id",
            "must bind a deterministic opportunity-score digest",
        )
    if item["triage_action_id"] is not None:
        _optional_text(item["triage_action_id"], "$.triage_action_id")
    if item["rights_status"] not in {
        "verified_local_sources",
        "review_required",
        "blocked_missing_rights",
    }:
        _fail("rights_status", "$.rights_status", "has an unsupported value")
    if normalized_gates["rights"]["passed"]:
        if item["rights_status"] != "verified_local_sources":
            _fail("rights_status", "$.rights_status", "does not match the rights gate")
    elif item["rights_status"] == "verified_local_sources":
        _fail("rights_status", "$.rights_status", "cannot claim verified failed rights")
    core_passed = all(
        normalized_gates[name]["passed"]
        for name in GATE_ORDER
        if name != "marker_action"
    )
    expected_marking = bool(core_passed and not item["resource_gap"])
    expected_drafting = bool(
        expected_marking and normalized_gates["marker_action"]["passed"]
    )
    if item["marking_allowed"] is not expected_marking:
        _fail("gate_consistency", "$.marking_allowed", "does not rederive")
    if item["drafting_allowed"] is not expected_drafting:
        _fail("gate_consistency", "$.drafting_allowed", "does not rederive")
    for field in ("marking_allowed", "drafting_allowed", "resource_gap"):
        if not isinstance(item[field], bool):
            _fail("boolean", "$.%s" % field, "must be boolean")
    if item["resource_gap"]:
        expected_route = "data_repair"
    elif expected_marking and not expected_drafting:
        expected_route = "private_curator_marking"
    elif expected_drafting:
        expected_route = "card_candidate_drafting"
    elif not normalized_gates["rights"]["passed"] or not normalized_gates[
        "integrity"
    ]["passed"]:
        expected_route = "hard_gate_review"
    elif (
        not normalized_gates["sense"]["passed"]
        or not normalized_gates["evidence"]["passed"]
        or not normalized_gates["obligations"]["passed"]
    ):
        expected_route = "evidence_repair"
    elif not normalized_gates["calibration"]["passed"]:
        expected_route = "calibration_review"
    elif not normalized_gates["review"]["passed"]:
        expected_route = "bilingual_review"
    else:
        expected_route = "candidate_design_review"
    if item["route"] != expected_route:
        _fail("route", "$.route", "must equal %s" % expected_route)
    if expected_drafting and item["triage_action_id"] is None:
        _fail(
            "marker_action",
            "$.triage_action_id",
            "a draftable marker must bind its curator action",
        )
    normalized = copy.deepcopy(item)
    normalized["gate_results"] = normalized_gates
    normalized["reason_codes"] = reasons
    normalized["missing_content"] = _strings(
        item["missing_content"], "$.missing_content"
    )
    for digest_field in ("marker_sha256", "input_sha256"):
        digest = item[digest_field]
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            _fail("digest", "$.%s" % digest_field, "must be lowercase SHA-256")
    basis = copy.deepcopy(normalized)
    marker_id = basis.pop("marker_id")
    supplied_digest = basis.pop("marker_sha256")
    expected_digest = _digest(basis)
    if supplied_digest != expected_digest:
        _fail("marker_digest", "$.marker_sha256", "does not rederive")
    expected_id = "urn:hapa:language:card-opportunity-marker:sha256:" + expected_digest
    if marker_id != expected_id:
        _fail("marker_identity", "$.marker_id", "does not bind the marker digest")
    return normalized


def _proposal_uuid(seed: str, role: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "hapa.language.card-forge.v1:%s:%s" % (seed, role)))


def _identity(seed: str, kind: str, role: str) -> Dict[str, Any]:
    return identity_fixture(kind, _proposal_uuid(seed, role))


def _claim_scope(
    opportunity: Mapping[str, Any], content: Mapping[str, Any]
) -> Dict[str, Any]:
    scope = copy.deepcopy(content["scope"])
    scope["languages"] = sorted(
        {opportunity["source_language"], opportunity["target_language"]}
    )
    return scope


def _graph_scope(content: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "regions": list(content["scope"]["regions"]),
        "communities": list(content["scope"]["communities"]),
        "registers": list(content["scope"]["registers"]),
        "interaction_contexts": list(content["scope"]["interaction_contexts"]),
        "time": copy.deepcopy(content["scope"]["time"]),
        "note": content["register"]["scope_note"],
    }


def _proposal_artifacts(
    opportunity: Mapping[str, Any],
    score: Mapping[str, Any],
    action: Mapping[str, Any],
    content: Mapping[str, Any],
    marker: Mapping[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    mechanic = _mechanic_for(opportunity, content)
    if mechanic is None:  # Defensive; the marker already fails this state.
        _fail("mechanic", "$.content", "no frozen Card mechanic mapping exists")
    card_type, mechanic_name, target_kind = mechanic
    seed = _digest(
        {
            "opportunity": opportunity,
            "score_sha256": score["score_sha256"],
            "triage_action": action,
            "content": content,
            "marker_id": marker["marker_id"],
            "mechanic": mechanic,
        }
    )

    graph_identity = _identity(seed, "meaning_graph", "meaning-graph")
    source_identity = _identity(seed, "lexical_sense", "source-sense")
    target_identity = _identity(seed, target_kind, "target-realization")
    residual_identity = _identity(seed, "semantic_residual", "semantic-residual")
    claim_identity = _identity(seed, "claim", "claim-proposal")

    evidence_ids = sorted(
        set(content["evidence_ids"])
        | set(opportunity["signal_ids"])
        | set(opportunity["lexical_evidence_ids"])
        | set(opportunity["usage_evidence_ids"])
        | set(opportunity["counterevidence_ids"])
    )
    source_ids = sorted(set(content["source_ids"]) | set(opportunity["snapshot_ids"]))
    scope = _claim_scope(opportunity, content)
    graph_scope = _graph_scope(content)
    candidate_event_id = (
        "urn:hapa:language:event:card-candidate-proposal:sha256:" + seed
    )

    source_object = {
        "identity": source_identity,
        "kind": "lexical_sense",
        "labels": [
            {
                "language": opportunity["source_language"],
                "text": content["source_expression"],
            }
        ],
        "language": opportunity["source_language"],
        "scope": graph_scope,
        "representation_method": None,
        "external_mappings": [
            {
                "system": "hapa.language.expression-opportunity",
                "external_id": opportunity["source_lexical_sense_id"],
                "mapping_type": "exact",
                "evidence_ids": evidence_ids,
                "scope": graph_scope,
                "extensions": {},
            }
        ],
        "extensions": {
            "hapa.language.definition": content["sense_definition"],
            "hapa.language.proposal-only": True,
        },
    }
    target_object = {
        "identity": target_identity,
        "kind": target_kind,
        "labels": [
            {
                "language": opportunity["target_language"],
                "text": content["target_expression"],
            }
        ],
        "language": opportunity["target_language"],
        "scope": graph_scope,
        "representation_method": None,
        "external_mappings": [],
        "extensions": {
            "hapa.language.pronunciation": copy.deepcopy(content["pronunciation"]),
            "hapa.language.proposal-only": True,
            "hapa.language.register": copy.deepcopy(content["register"]),
            "hapa.language.target-realization": opportunity["target_realization"],
        },
    }
    residual_object = {
        "identity": residual_identity,
        "kind": "semantic_residual",
        "labels": [
            {
                "language": opportunity["target_language"],
                "text": content["natural_explanation"],
            }
        ],
        "language": opportunity["target_language"],
        "scope": graph_scope,
        "representation_method": None,
        "external_mappings": [],
        "extensions": {"hapa.language.proposal-only": True},
    }
    relation_identity = _identity(seed, "meaning_link", "sense-realization-link")
    graph = validate_meaning_graph(
        {
            "identity": graph_identity,
            "objects": [source_object, target_object, residual_object],
            "links": [
                {
                    "identity": relation_identity,
                    "from_id": source_identity["global_id"],
                    "relation": "candidate_%s" % opportunity["target_realization"],
                    "to_id": target_identity["global_id"],
                    "residual_ids": [residual_identity["global_id"]],
                    "extensions": {"hapa.language.proposal-only": True},
                }
            ],
            "extensions": {
                "hapa.language.marker-id": marker["marker_id"],
                "hapa.language.proposed-mechanic": mechanic_name,
                "hapa.language.proposal-only": True,
            },
        }
    )

    claim = validate_claim(
        {
            "identity": claim_identity,
            "subject_id": source_identity["global_id"],
            "relation": "candidate_target_realization",
            "object": {
                "kind": "expression_opportunity_proposal",
                "target_id": target_identity["global_id"],
                "target_realization": opportunity["target_realization"],
                "target_expression": content["target_expression"],
                "natural_explanation": content["natural_explanation"],
                "pronunciation": copy.deepcopy(content["pronunciation"]),
                "register": copy.deepcopy(content["register"]),
                "context": copy.deepcopy(content["context"]),
            },
            "scope": scope,
            "author": copy.deepcopy(content["author"]),
            "evidence": evidence_ids,
            "confidence": {
                "value": score["scientific_confidence_basis_points"] / 10000.0,
                "basis": "Pair-calibrated expression-opportunity evidence; proposal only.",
                "uncertainty": "Independent Card governance and teaching review remain required.",
            },
            "validation_facets": [
                {
                    "facet": "candidate",
                    "actor_id": content["author"]["actor_id"],
                    "authority_role": "machine_proposer",
                    "event_id": candidate_event_id,
                    "evidence_ids": evidence_ids,
                    "scope": scope,
                },
                {
                    "facet": "machine_inferred",
                    "actor_id": content["author"]["actor_id"],
                    "authority_role": "machine_proposer",
                    "event_id": candidate_event_id,
                    "evidence_ids": evidence_ids,
                    "scope": scope,
                },
            ],
            "competes_with": [],
            "supersedes": [],
            "retracts": [],
            "origin_kind": "machine_proposal",
            "extensions": {
                "hapa.language.accepted-for-teaching": False,
                "hapa.language.marker-id": marker["marker_id"],
                "hapa.language.proposed-mechanic": mechanic_name,
                "hapa.language.proposal-only": True,
                "hapa.language.publication-status": "not_published",
            },
        }
    )

    target_role = {
        "contrast": "contrast",
        "construction": "construction",
        "expression": "form",
        "register": "construal",
        "cultural_practice": "frame",
    }[target_kind]
    graph_refs: Dict[str, List[str]] = {
        "focal": [source_identity["global_id"]],
        "contrast": [],
        "frame": [],
        "construal": [],
        "construction": [],
        "form": [],
        "residual": [residual_identity["global_id"]],
        "claim": [claim_identity["global_id"]],
        "evidence": evidence_ids,
        "source": source_ids,
    }
    graph_refs[target_role].append(target_identity["global_id"])

    quality_observations: List[Dict[str, Any]] = [
        {
            "dimension": "completeness",
            "value": 1.0,
            "event_ids": [marker["marker_id"]],
            "reversible": True,
        },
        {
            "dimension": "evidence",
            "value": score["components"]["evidence_quality"] / 10000.0,
            "event_ids": evidence_ids,
            "reversible": True,
        },
    ]
    quality = {
        "observations": quality_observations,
        "derived": derive_quality(quality_observations),
    }
    mechanics = _lesson_mechanics(mechanic_name, content)
    card_identity = _identity(seed, "card_manifest", "card-manifest-proposal")
    card = validate_card_manifest(
        {
            "identity": card_identity,
            "card_type": card_type,
            "labels": [
                {
                    "language": opportunity["source_language"],
                    "text": content["source_expression"],
                },
                {
                    "language": opportunity["target_language"],
                    "text": content["target_expression"],
                },
            ],
            "intended_outcome": content["natural_explanation"],
            "languages": sorted(
                {opportunity["source_language"], opportunity["target_language"]}
            ),
            "scope": {
                **copy.deepcopy(content["scope"]),
                "register_note": content["register"]["scope_note"],
                "opportunity_id": opportunity["opportunity_id"],
            },
            "graph_refs": graph_refs,
            "mechanics": mechanics,
            "lesson": {
                "duration_minutes": 5,
                "sequence": [
                    "ground_rights_cleared_context",
                    "elicit_existing_model",
                    "reveal_scoped_difference",
                    "practice_novel_context",
                    "teach_back",
                ],
                "variants": ["text_only_candidate"],
                "prerequisite_ids": [],
                "contribution_invitation": (
                    "Propose a scoped example, correction, or disagreement for "
                    "independent review."
                ),
                "delayed_review": {
                    "after_days": 2,
                    "dimensions": [
                        "recognition",
                        "production",
                        "conceptual_interpretation",
                        "confidence",
                    ],
                },
            },
            "validation_facets": ["candidate", "inference"],
            "learner_data_policy": {
                "default_privacy": "private_local",
                "public_derivative_requires_consent": True,
                "raw_attempt_exportable": False,
            },
            "availability": {
                "state": "partial",
                "media": "available"
                if content["pronunciation"]["relevant"]
                and content["pronunciation"]["value"]
                else "not_applicable_or_unavailable",
                "gaps": {
                    "teaching_governance": "required: teaching-curator review",
                    "outcomes": "missing: no learner outcome evidence",
                },
            },
            "sync": {
                "state": "local-unacknowledged",
                "unit": "proposal-only-card-candidate",
                "private_learner_feed": "never_export_by_default",
            },
            "quality": quality,
            "extensions": {
                "hapa.language.accepted-for-teaching": False,
                "hapa.language.marker-id": marker["marker_id"],
                "hapa.language.proposed-mechanic": mechanic_name,
                "hapa.language.proposal-only": True,
                "hapa.language.publication-status": "not_published",
                "hapa.language.review-requirements": list(
                    content["review_requirements"]
                ),
            },
        }
    )
    return card, graph, claim


def _lesson_mechanics(mechanic: str, content: Mapping[str, Any]) -> Dict[str, Any]:
    # These are transparent pedagogical proposal templates.  All linguistic
    # assertions and examples come verbatim from the reviewed content packet.
    protocols = {
        "expression-compression": (
            "Compare the supplied source expression and target paraphrase in "
            "the rights-cleared context; identify what the paraphrase distributes."
        ),
        "contrast": (
            "Sort the supplied expressions by the reviewed contrast and explain "
            "the residual in a novel scoped context."
        ),
        "phrase": (
            "Reconstruct the supplied lexicalized phrase, then contrast it with "
            "a literal word-by-word transfer."
        ),
        "construction": (
            "Use the supplied construction in a novel scoped context while "
            "preserving its reviewed form and register constraints."
        ),
        "usage-choice": (
            "Choose between the supplied expressions for two register-scoped "
            "contexts and explain the evidence-backed choice."
        ),
        "context": (
            "Ground the supplied cultural referent in its reviewed context and "
            "explain why an isolated word substitution is incomplete."
        ),
    }
    return {
        "cue": content["context"]["text"],
        "practice_protocol": protocols[mechanic],
        "effect": content["natural_explanation"],
        "misconception": (
            "A dictionary edge or compact substitution proves identical sense, "
            "scope, and use."
        ),
        "guardrails": [
            "Keep the directed language pair visible",
            "Preserve register, community, and time scope",
            "Treat the explanation and Claim as proposal-only",
            "Do not infer lexical absence from missing dictionary coverage",
        ],
        "preserve_note": (
            "Preserve overlap, ambiguity, and semantic residuals; do not force "
            "either language through a privileged pivot."
        ),
        "success_test": {
            "observable": (
                "In one novel scoped context, the learner selects or constructs "
                "a defensible realization and explains the supplied distinction."
            ),
            "criterion": (
                "One evidence-consistent choice plus an explanation that names "
                "the reviewed register or residual; confidence recorded separately."
            ),
        },
    }


def forge_card_candidate(
    opportunity: Mapping[str, Any],
    value_score: Mapping[str, Any],
    *,
    triage_action: Optional[Mapping[str, Any]] = None,
    content: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Forge a deterministic proposal set, or a typed blocked receipt.

    A blocked result contains no candidate brief or domain artifacts.  This is
    intentional: missing content is represented by marker reason codes and
    paths rather than fabricated examples or explanations.
    """

    normalized_opportunity = _normalize_opportunity(opportunity)
    normalized_score = _normalize_score(value_score)
    normalized_action = _normalize_action(triage_action)
    normalized_content = normalize_forge_content(content)
    marker = inspect_card_opportunity(
        normalized_opportunity,
        normalized_score,
        triage_action=normalized_action,
        content=normalized_content,
    )

    if not marker["drafting_allowed"]:
        status = "blocked"
        brief: Optional[Dict[str, Any]] = None
        artifacts = {
            name: {
                "authority": "proposal_only",
                "status": "not_generated",
                "reason_codes": list(marker["reason_codes"]),
                "value": None,
            }
            for name in ("card_manifest", "meaning_graph", "claim")
        }
    else:
        if normalized_action is None:  # Narrow the type after marker validation.
            _fail("marker_action", "$.triage_action", "validated action required")
        card, graph, claim = _proposal_artifacts(
            normalized_opportunity,
            normalized_score,
            normalized_action,
            normalized_content,
            marker,
        )
        evidence_ids = sorted(
            set(normalized_content["evidence_ids"])
            | set(normalized_opportunity["signal_ids"])
            | set(normalized_opportunity["lexical_evidence_ids"])
            | set(normalized_opportunity["usage_evidence_ids"])
            | set(normalized_opportunity["counterevidence_ids"])
        )
        source_ids = sorted(
            set(normalized_content["source_ids"])
            | set(normalized_opportunity["snapshot_ids"])
        )
        brief_basis = {
            "opportunity_id": normalized_opportunity["opportunity_id"],
            "marker_id": marker["marker_id"],
            "score_sha256": normalized_score["score_sha256"],
            "triage_action_id": normalized_action["action_id"],
            "graph_entity_ids": sorted(
                item["identity"]["global_id"] for item in graph["objects"]
            ),
            "claim_proposal_ids": [claim["identity"]["global_id"]],
            "evidence_ids": evidence_ids,
            "source_ids": source_ids,
            "content_sha256": _digest(normalized_content),
        }
        brief = validate_card_candidate_brief(
            {
                "schema_version": "hapa.language.card-candidate-brief.v1",
                "brief_id": "urn:hapa:language:card-candidate-brief:sha256:"
                + _digest(brief_basis),
                "opportunity_id": normalized_opportunity["opportunity_id"],
                "proposed_card_type": marker["proposed_card_type"],
                "proposed_mechanic": marker["proposed_mechanic"],
                "graph_entity_ids": brief_basis["graph_entity_ids"],
                "claim_proposal_ids": brief_basis["claim_proposal_ids"],
                "evidence_ids": evidence_ids,
                "source_ids": source_ids,
                "score_projection_id": marker["score_projection_id"],
                "triage_action_id": normalized_action["action_id"],
                "rights_status": "verified_local_sources",
                "review_requirements": list(
                    normalized_content["review_requirements"]
                ),
                "missing_evidence": [],
                "candidate_only": True,
                "accepted_for_teaching": False,
                "publication_status": "not_published",
                "extensions": {
                    "hapa.language.marker-id": marker["marker_id"],
                    "hapa.language.proposal-only": True,
                },
            }
        )
        status = "proposal_ready"
        artifacts = {
            "card_manifest": {
                "authority": "proposal_only",
                "status": "validated",
                "reason_codes": [],
                "value": card,
            },
            "meaning_graph": {
                "authority": "proposal_only",
                "status": "validated",
                "reason_codes": [],
                "value": graph,
            },
            "claim": {
                "authority": "proposal_only",
                "status": "validated",
                "reason_codes": [],
                "value": claim,
            },
        }

    basis: Dict[str, Any] = {
        "schema_version": FORGE_SCHEMA,
        "status": status,
        "marker": marker,
        "brief": brief,
        "artifacts": artifacts,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "publication_side_effect": False,
        "authoritative_card_created": False,
    }
    receipt_sha256 = _digest(basis)
    receipt = {
        **basis,
        "forge_id": "urn:hapa:language:card-candidate-forge:sha256:"
        + receipt_sha256,
        "receipt_sha256": receipt_sha256,
    }
    return validate_card_candidate_forge(receipt)


def validate_card_candidate_forge(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate a forge receipt and all embedded proposal artifacts."""

    item = dict(_mapping(value, "$"))
    fields = {
        "schema_version",
        "forge_id",
        "receipt_sha256",
        "status",
        "marker",
        "brief",
        "artifacts",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "publication_side_effect",
        "authoritative_card_created",
    }
    missing = sorted(fields - set(item))
    if missing:
        _fail("required", "$", "missing fields: %s" % ", ".join(missing))
    _closed(item, fields, "$")
    if item["schema_version"] != FORGE_SCHEMA:
        _fail("schema_version", "$.schema_version", "unsupported forge schema")
    if item["status"] not in {"blocked", "proposal_ready"}:
        _fail("status", "$.status", "must be blocked or proposal_ready")
    marker = validate_card_opportunity_marker(item["marker"])
    if (
        item["candidate_only"] is not True
        or item["accepted_for_teaching"] is not False
        or item["publication_status"] != "not_published"
        or item["publication_side_effect"] is not False
        or item["authoritative_card_created"] is not False
    ):
        _fail("authority_boundary", "$", "forge receipts are proposal-only")
    artifacts_raw = _mapping(item["artifacts"], "$.artifacts")
    if set(artifacts_raw) != {"card_manifest", "meaning_graph", "claim"}:
        _fail("artifact_set", "$.artifacts", "must contain the exact proposal set")
    artifacts: Dict[str, Dict[str, Any]] = {}
    for name in ("card_manifest", "meaning_graph", "claim"):
        envelope = dict(_mapping(artifacts_raw[name], "$.artifacts.%s" % name))
        if set(envelope) != {"authority", "status", "reason_codes", "value"}:
            _fail(
                "artifact_contract",
                "$.artifacts.%s" % name,
                "must contain authority, status, reason_codes, and value",
            )
        if envelope["authority"] != "proposal_only":
            _fail(
                "authority_boundary",
                "$.artifacts.%s.authority" % name,
                "must be proposal_only",
            )
        envelope["reason_codes"] = _strings(
            envelope["reason_codes"], "$.artifacts.%s.reason_codes" % name
        )
        artifacts[name] = envelope
    if item["status"] == "blocked":
        if marker["drafting_allowed"]:
            _fail("status", "$.status", "a draftable marker cannot be blocked")
        if item["brief"] is not None:
            _fail("blocked_artifact", "$.brief", "must be null when blocked")
        for name, envelope in artifacts.items():
            if (
                envelope["status"] != "not_generated"
                or envelope["value"] is not None
                or envelope["reason_codes"] != marker["reason_codes"]
            ):
                _fail(
                    "blocked_artifact",
                    "$.artifacts.%s" % name,
                    "must retain the marker reasons and no fabricated value",
                )
        brief = None
    else:
        if not marker["drafting_allowed"]:
            _fail("status", "$.status", "proposal_ready requires a draftable marker")
        try:
            brief = validate_card_candidate_brief(item["brief"])
            artifacts["card_manifest"]["value"] = validate_card_manifest(
                artifacts["card_manifest"]["value"]
            )
            artifacts["meaning_graph"]["value"] = validate_meaning_graph(
                artifacts["meaning_graph"]["value"]
            )
            artifacts["claim"]["value"] = validate_claim(
                artifacts["claim"]["value"]
            )
        except ContractError as exc:
            raise CardForgeError(
                "proposal_artifact_invalid",
                exc.path,
                "%s: %s" % (exc.code, exc.message),
            ) from exc
        card_value = artifacts["card_manifest"]["value"]
        graph_value = artifacts["meaning_graph"]["value"]
        claim_value = artifacts["claim"]["value"]
        for name, envelope in artifacts.items():
            if envelope["status"] != "validated" or envelope["reason_codes"]:
                _fail(
                    "artifact_status",
                    "$.artifacts.%s" % name,
                    "a ready proposal must be validated with no reasons",
                )
        if (
            brief["candidate_only"] is not True
            or brief["accepted_for_teaching"] is not False
            or brief["publication_status"] != "not_published"
        ):
            _fail("authority_boundary", "$.brief", "brief must remain candidate-only")
        if brief["opportunity_id"] != marker["opportunity_id"]:
            _fail("brief_binding", "$.brief.opportunity_id", "does not bind the marker")
        if brief["score_projection_id"] != marker["score_projection_id"]:
            _fail("brief_binding", "$.brief.score_projection_id", "does not bind the marker")
        if brief["triage_action_id"] != marker["triage_action_id"]:
            _fail("brief_binding", "$.brief.triage_action_id", "does not bind the marker")
        if (
            brief["extensions"].get("hapa.language.proposal-only") is not True
            or brief["extensions"].get("hapa.language.marker-id")
            != marker["marker_id"]
        ):
            _fail("authority_boundary", "$.brief.extensions", "must bind proposal custody")
        card_extensions = card_value["extensions"]
        graph_extensions = graph_value["extensions"]
        claim_extensions = claim_value["extensions"]
        if (
            card_extensions.get("hapa.language.proposal-only") is not True
            or card_extensions.get("hapa.language.accepted-for-teaching") is not False
            or card_extensions.get("hapa.language.publication-status")
            != "not_published"
            or card_extensions.get("hapa.language.marker-id") != marker["marker_id"]
            or card_extensions.get("hapa.language.proposed-mechanic")
            != brief["proposed_mechanic"]
            or "candidate" not in card_value["validation_facets"]
            or "accepted_for_teaching" in card_value["validation_facets"]
        ):
            _fail(
                "authority_boundary",
                "$.artifacts.card_manifest.value",
                "must remain an explicitly bound candidate proposal",
            )
        if (
            graph_extensions.get("hapa.language.proposal-only") is not True
            or graph_extensions.get("hapa.language.marker-id") != marker["marker_id"]
            or graph_extensions.get("hapa.language.proposed-mechanic")
            != brief["proposed_mechanic"]
        ):
            _fail(
                "authority_boundary",
                "$.artifacts.meaning_graph.value.extensions",
                "must remain an explicitly bound proposal",
            )
        claim_facets = {
            facet["facet"] for facet in claim_value["validation_facets"]
        }
        if (
            claim_value["origin_kind"] != "machine_proposal"
            or claim_extensions.get("hapa.language.proposal-only") is not True
            or claim_extensions.get("hapa.language.accepted-for-teaching") is not False
            or claim_extensions.get("hapa.language.publication-status")
            != "not_published"
            or claim_extensions.get("hapa.language.marker-id") != marker["marker_id"]
            or "candidate" not in claim_facets
            or "accepted_for_teaching" in claim_facets
        ):
            _fail(
                "authority_boundary",
                "$.artifacts.claim.value",
                "must remain a scoped machine proposal without acceptance",
            )
        graph_object_ids = sorted(
            graph_object["identity"]["global_id"]
            for graph_object in graph_value["objects"]
        )
        if brief["graph_entity_ids"] != graph_object_ids:
            _fail(
                "brief_binding",
                "$.brief.graph_entity_ids",
                "must equal the generated graph-object identities",
            )
        if brief["claim_proposal_ids"] != [claim_value["identity"]["global_id"]]:
            _fail(
                "brief_binding",
                "$.brief.claim_proposal_ids",
                "must equal the generated Claim proposal identity",
            )
        if sorted(brief["evidence_ids"]) != sorted(claim_value["evidence"]):
            _fail(
                "brief_binding",
                "$.brief.evidence_ids",
                "must equal the generated Claim evidence",
            )
        if sorted(card_value["graph_refs"]["evidence"]) != sorted(
            brief["evidence_ids"]
        ):
            _fail(
                "brief_binding",
                "$.artifacts.card_manifest.value.graph_refs.evidence",
                "must equal the candidate-brief evidence",
            )
        if sorted(card_value["graph_refs"]["source"]) != sorted(brief["source_ids"]):
            _fail(
                "brief_binding",
                "$.artifacts.card_manifest.value.graph_refs.source",
                "must equal the candidate-brief sources",
            )
        if card_value["graph_refs"]["claim"] != brief["claim_proposal_ids"]:
            _fail(
                "brief_binding",
                "$.artifacts.card_manifest.value.graph_refs.claim",
                "must equal the candidate-brief Claim proposals",
            )
        if card_value["card_type"] != brief["proposed_card_type"]:
            _fail(
                "brief_binding",
                "$.artifacts.card_manifest.value.card_type",
                "must equal the proposed Card type",
            )
        if claim_value["subject_id"] not in set(graph_object_ids):
            _fail(
                "graph_binding",
                "$.artifacts.claim.value.subject_id",
                "must reference a generated graph object",
            )
        claim_target = claim_value["object"].get("target_id")
        if claim_target not in set(graph_object_ids):
            _fail(
                "graph_binding",
                "$.artifacts.claim.value.object.target_id",
                "must reference a generated graph object",
            )

    normalized = copy.deepcopy(item)
    normalized["marker"] = marker
    normalized["brief"] = brief
    normalized["artifacts"] = artifacts
    supplied_digest = normalized.pop("receipt_sha256")
    forge_id = normalized.pop("forge_id")
    if (
        not isinstance(supplied_digest, str)
        or len(supplied_digest) != 64
        or any(ch not in "0123456789abcdef" for ch in supplied_digest)
    ):
        _fail("digest", "$.receipt_sha256", "must be lowercase SHA-256")
    expected_digest = _digest(normalized)
    if supplied_digest != expected_digest:
        _fail("receipt_digest", "$.receipt_sha256", "does not rederive")
    expected_id = "urn:hapa:language:card-candidate-forge:sha256:" + expected_digest
    if forge_id != expected_id:
        _fail("forge_identity", "$.forge_id", "does not bind the receipt digest")
    normalized["forge_id"] = forge_id
    normalized["receipt_sha256"] = supplied_digest
    return normalized


__all__ = [
    "CONTENT_SCHEMA",
    "FORGE_SCHEMA",
    "GATE_ORDER",
    "MARKER_SCHEMA",
    "CardForgeError",
    "forge_card_candidate",
    "inspect_card_opportunity",
    "normalize_forge_content",
    "validate_card_candidate_forge",
    "validate_card_opportunity_marker",
]
