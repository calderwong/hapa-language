"""Deterministic, evidence-obligation-first Card recommendations.

The recommendation core is deliberately pure.  It receives an explicit UTC
``as_of`` value plus already-scoped private projections, performs integer
basis-point arithmetic, and returns a transparent projection.  It never reads
the clock, storage, aggregate-learning statistics, popularity, activity, or an
LLM signal.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..contracts import ContractError
from .learning import (
    CORE_MASTERY_DIMENSIONS,
    EVIDENCE_SOURCES,
    MASTERY_DIMENSIONS,
    TRAJECTORY_STAGES,
)
from .lessons import LESSON_DIMENSIONS, LESSON_STAGE_IDS
from .trajectories import (
    validate_transfer_hypothesis,
    validate_transfer_hypothesis_lineage,
)


RECOMMENDATION_POLICY_VERSION = "hapa.language.recommendation-policy.v1"
RECOMMENDATION_PROFILE_SCHEMA = "hapa.language.recommendation-profile.v1"
RECOMMENDATION_REQUEST_SCHEMA = "hapa.language.recommendation-request.v1"
RECOMMENDATION_PROJECTION_SCHEMA = "hapa.language.recommendation-projection.v1"
RECOMMENDATION_TRUTH_STATUS = "candidate_curriculum_judgment"
PRACTICE_SCHEMA = "hapa.language.practice-evidence.v2"

FACTOR_NAMES = (
    "functional_communicative_leverage",
    "compositional_leverage",
    "conceptual_divergence",
    "transfer_risk",
    "social_misunderstanding_risk",
    "cultural_perspective_gain",
    "emotional_leverage",
    "personal_relevance",
    "evidence_confidence",
    "retention_gain",
    "bridge_strength",
    "interaction_cost",
)
STATIC_FACTOR_NAMES = FACTOR_NAMES[:7] + ("evidence_confidence",)
GOAL_NAMES = (
    "notice_meaning_differences",
    "conversation",
    "reading_writing",
    "heritage_reconnection",
    "travel_daily_life",
    "teaching_research",
)
EVIDENCE_DIMENSIONS = (
    "recognition",
    "production",
    "conceptual_interpretation",
    "confidence",
    "pronunciation",
    "cultural_nuance",
    "gesture_observation",
    "gesture_interpretation",
    "gesture_imitation",
    "gesture_context_production",
    "retention",
    "teach_back",
)
RELATION_COEFFICIENT_BP = {
    "possible_bridge": 10000,
    "possible_influence": 7500,
    "alternative_explanation": 5000,
}
EXCLUDED_INPUTS = (
    "clicks",
    "dwell_time",
    "impressions",
    "streaks",
    "xp_or_credit",
    "engagement_or_activity_volume",
    "source_or_corpus_or_media_count",
    "graph_degree",
    "speaker_population_or_market_size",
    "language_or_card_popularity",
    "aggregate_cohort_size_or_means",
    "lesson_revision_source_count",
    "llm_or_model_output",
)
_UTC_TIMESTAMP = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})T(?P<time>\d{2}:\d{2}:\d{2})(?P<fraction>\.\d{1,6})?Z$"
)
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_.:-]{0,95}$")
_LESSON_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_SAFE_IDENTITY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_RETENTION_FIELDS = {"policy", "delete_after", "withdrawal_state"}
_RETENTION_POLICIES = {"local_until_deleted", "delete_after"}
_WITHDRAWAL_STATES = {"active", "withdrawn", "deletion_requested", "deleted"}
_LESSON_DIMENSION_FIELDS = {
    "status",
    "observations",
    "latest_value",
    "latest_evidence_strength",
    "latest_source",
    "latest_stage_id",
}
_LESSON_EVIDENCE_SOURCES = {
    "learner_action",
    "self_report",
    "facilitator_observation",
    "delayed_recall",
}
_MASTERY_FIELDS = {
    "value",
    "evidence_strength",
    "evidence_source",
    "uncertainty",
    "source_stage",
    "observed",
    "mastery_claimed",
}
_LESSON_TRACE_FIELDS = {
    "trace_id",
    "stage_id",
    "stage_index",
    "observed_at",
    "outcome",
    "dimensions",
    "form_errors",
    "concept_errors",
    "response_language",
    "contribution_intent",
    "privacy_class",
    "export_class",
}
_LESSON_OUTCOMES = {"observed", "skipped", "needs_retry"}
_LESSON_CONTRIBUTION_INTENTS = {"declined", "considering", "draft_requested"}
_SAFE_LANGUAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,31}$")


class RecommendationError(ValueError):
    """Stable fail-closed recommendation contract error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise RecommendationError(code, message)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _timestamp(value: Any, field: str) -> Tuple[str, datetime]:
    if not isinstance(value, str):
        _fail("invalid_timestamp", "%s must be a canonical UTC timestamp" % field)
    match = _UTC_TIMESTAMP.fullmatch(value)
    if match is None:
        _fail("invalid_timestamp", "%s must be a canonical UTC timestamp" % field)
    fraction = match.group("fraction")
    padded = "" if fraction is None else "." + fraction[1:].ljust(6, "0")
    try:
        parsed = datetime.fromisoformat(
            "%sT%s%s+00:00" % (match.group("date"), match.group("time"), padded)
        )
    except ValueError:
        _fail("invalid_timestamp", "%s must contain a valid date and time" % field)
    rendered = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if parsed.microsecond:
        rendered += "." + ("%06d" % parsed.microsecond).rstrip("0")
    return rendered + "Z", parsed.astimezone(timezone.utc)


def _basis_points(value: Any, field: str, *, maximum: int = 10000) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("invalid_profile", "%s must be an integer basis-point value" % field)
    if value < 0 or value > maximum:
        _fail("invalid_profile", "%s is outside its basis-point range" % field)
    return value


def _weight_basis_points(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        _fail("invalid_weights", "%s must be a finite number" % field)
    if isinstance(value, float) and not math.isfinite(value):
        _fail("invalid_weights", "%s must be finite" % field)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        _fail("invalid_weights", "%s must be a finite number" % field)
    if not number.is_finite() or number < 0 or number > 2:
        _fail("invalid_weights", "%s must be between 0 and 2" % field)
    scaled = number * Decimal(10000)
    if scaled != scaled.to_integral_value():
        _fail("invalid_weights", "%s may use at most four decimal places" % field)
    return int(scaled)


def _unit(value_bp: int) -> float:
    return value_bp / 10000.0


def _unit_basis_points(value: Any, field: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, Decimal))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        _fail("invalid_practice_history", "%s must be a finite unit number" % field)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        _fail("invalid_practice_history", "%s must be a finite unit number" % field)
    if not number.is_finite() or number < 0 or number > 1:
        _fail("invalid_practice_history", "%s must be within [0,1]" % field)
    return int((number * Decimal(10000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _display_ratio(numerator: int, denominator: int) -> float:
    return float(
        (Decimal(numerator) / Decimal(denominator)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    )


def _round_div(numerator: int, denominator: int) -> int:
    return (numerator + denominator // 2) // denominator


def _uncertain_interval(value_bp: int, uncertainty_bp: int) -> List[float]:
    lower = _round_div(value_bp * (10000 - uncertainty_bp), 10000)
    upper = value_bp + _round_div((10000 - value_bp) * uncertainty_bp, 10000)
    return [_unit(lower), _unit(upper)]


def _profile_measure(value: Any, field: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("invalid_profile", "%s must be an object" % field)
    required = {
        "value_bp",
        "uncertainty_bp",
        "basis",
        "evidence_refs",
        "review_status",
    }
    if set(value) != required:
        _fail("invalid_profile", "%s must use the exact measure fields" % field)
    basis = value.get("basis")
    refs = value.get("evidence_refs")
    if not isinstance(basis, str) or not basis.strip():
        _fail("invalid_profile", "%s.basis must be non-empty" % field)
    if (
        not isinstance(refs, list)
        or not refs
        or any(not isinstance(ref, str) or not ref for ref in refs)
        or len(refs) != len(set(refs))
    ):
        _fail("invalid_profile", "%s.evidence_refs must be unique non-empty strings" % field)
    if value.get("review_status") not in {"unreviewed", "review_required", "reviewed_candidate"}:
        _fail("invalid_profile", "%s.review_status is unsupported" % field)
    return {
        "value_bp": _basis_points(value.get("value_bp"), field + ".value_bp"),
        "uncertainty_bp": _basis_points(
            value.get("uncertainty_bp"), field + ".uncertainty_bp"
        ),
        "basis": basis,
        "evidence_refs": sorted(refs),
        "review_status": value.get("review_status"),
    }


def validate_recommendation_profile(value: Any) -> Dict[str, Any]:
    """Validate one authored candidate profile without accepting it as truth."""

    if not isinstance(value, Mapping):
        _fail("invalid_profile", "recommendation profile must be an object")
    required = {
        "schema_version",
        "candidate_code",
        "card_id",
        "card_version",
        "truth_status",
        "static_factors",
        "goal_affinities",
        "difficulty_cost",
        "required_dimensions",
        "optional_dimensions",
        "blocked_dimensions",
        "misconception_rules",
        "bridge_explanations",
    }
    if set(value) != required:
        _fail("invalid_profile", "recommendation profile fields are not exact")
    if value.get("schema_version") != RECOMMENDATION_PROFILE_SCHEMA:
        _fail("invalid_profile", "recommendation profile schema is unsupported")
    code = value.get("candidate_code")
    if not isinstance(code, str) or not re.fullmatch(r"C\d{2}", code):
        _fail("invalid_profile", "candidate_code is invalid")
    if value.get("truth_status") != RECOMMENDATION_TRUTH_STATUS:
        _fail("invalid_profile", "candidate curriculum judgment boundary is required")
    if (
        not isinstance(value.get("card_id"), str)
        or not _SAFE_IDENTITY.fullmatch(value["card_id"])
    ):
        _fail("invalid_profile", "card_id is invalid")
    if (
        not isinstance(value.get("card_version"), str)
        or len(value["card_version"]) > 64
        or not _SAFE_IDENTITY.fullmatch(value["card_version"])
    ):
        _fail("invalid_profile", "card_version is invalid")

    static = value.get("static_factors")
    if not isinstance(static, Mapping) or tuple(sorted(static)) != tuple(sorted(STATIC_FACTOR_NAMES)):
        _fail("invalid_profile", "static_factors must contain the exact eight authored factors")
    normalized_static = {
        name: _profile_measure(static[name], "static_factors." + name)
        for name in STATIC_FACTOR_NAMES
    }
    affinities = value.get("goal_affinities")
    if not isinstance(affinities, Mapping) or tuple(sorted(affinities)) != tuple(sorted(GOAL_NAMES)):
        _fail("invalid_profile", "goal_affinities must contain the exact six goals")
    normalized_affinities = {
        name: _profile_measure(affinities[name], "goal_affinities." + name)
        for name in GOAL_NAMES
    }
    difficulty = _profile_measure(value.get("difficulty_cost"), "difficulty_cost")

    dimensions: Dict[str, List[str]] = {}
    for field in ("required_dimensions", "optional_dimensions", "blocked_dimensions"):
        rows = value.get(field)
        if not isinstance(rows, list) or any(row not in EVIDENCE_DIMENSIONS for row in rows):
            _fail("invalid_profile", "%s contains unsupported dimensions" % field)
        if len(rows) != len(set(rows)):
            _fail("invalid_profile", "%s must not repeat dimensions" % field)
        dimensions[field] = list(rows)
    assigned = set(dimensions["required_dimensions"]) | set(dimensions["optional_dimensions"]) | set(dimensions["blocked_dimensions"])
    if assigned != set(EVIDENCE_DIMENSIONS):
        _fail("invalid_profile", "evidence dimensions must be classified exactly once")
    if (
        set(dimensions["required_dimensions"]) & set(dimensions["optional_dimensions"])
        or set(dimensions["required_dimensions"]) & set(dimensions["blocked_dimensions"])
        or set(dimensions["optional_dimensions"]) & set(dimensions["blocked_dimensions"])
    ):
        _fail("invalid_profile", "evidence dimension classifications must not overlap")

    raw_rules = value.get("misconception_rules")
    if not isinstance(raw_rules, list) or not raw_rules:
        _fail("invalid_profile", "misconception_rules must not be empty")
    rules = []
    rule_keys = set()
    rule_fields = {
        "error_domain",
        "error_code",
        "resolution_feedback_code",
        "mapped_dimension",
        "social_risk_prior_bp",
    }
    for raw in raw_rules:
        if not isinstance(raw, Mapping) or set(raw) != rule_fields:
            _fail("invalid_profile", "misconception rule fields are not exact")
        domain = raw.get("error_domain")
        if domain not in {"form", "concept"}:
            _fail("invalid_profile", "misconception error_domain is unsupported")
        for field in ("error_code", "resolution_feedback_code"):
            if not isinstance(raw.get(field), str) or not _SAFE_CODE.fullmatch(raw[field]):
                _fail("invalid_profile", "misconception %s is invalid" % field)
        if raw.get("mapped_dimension") not in EVIDENCE_DIMENSIONS:
            _fail("invalid_profile", "misconception mapped_dimension is unsupported")
        key = (domain, raw["error_code"])
        if key in rule_keys:
            _fail("invalid_profile", "misconception rule is duplicated")
        rule_keys.add(key)
        rules.append(
            {
                "error_domain": domain,
                "error_code": raw["error_code"],
                "resolution_feedback_code": raw["resolution_feedback_code"],
                "mapped_dimension": raw["mapped_dimension"],
                "social_risk_prior_bp": _basis_points(
                    raw.get("social_risk_prior_bp"), "social_risk_prior_bp"
                ),
            }
        )
    rules.sort(key=lambda row: (row["error_domain"], row["error_code"]))

    raw_bridges = value.get("bridge_explanations")
    if not isinstance(raw_bridges, list):
        _fail("invalid_profile", "bridge_explanations must be a list")
    bridges = []
    bridge_keys = set()
    bridge_fields = {"language", "pattern_code", "relation", "explanation_code", "text"}
    for raw in raw_bridges:
        if not isinstance(raw, Mapping) or set(raw) != bridge_fields:
            _fail("invalid_profile", "bridge explanation fields are not exact")
        if raw.get("relation") not in set(RELATION_COEFFICIENT_BP) | {"possible_interference"}:
            _fail("invalid_profile", "bridge relation is unsupported")
        if any(not isinstance(raw.get(field), str) or not raw[field] for field in bridge_fields):
            _fail("invalid_profile", "bridge explanation strings must be non-empty")
        if len(raw["text"]) > 500:
            _fail("invalid_profile", "bridge explanation text exceeds 500 characters")
        if len(raw["language"]) > 64:
            _fail("invalid_profile", "bridge explanation language exceeds 64 characters")
        if not _SAFE_CODE.fullmatch(raw["pattern_code"]) or not _SAFE_CODE.fullmatch(raw["explanation_code"]):
            _fail("invalid_profile", "bridge explanation codes are invalid")
        key = (raw["language"], raw["pattern_code"], raw["relation"])
        if key in bridge_keys:
            _fail("invalid_profile", "bridge explanation is duplicated")
        bridge_keys.add(key)
        bridges.append(dict(raw))
    bridges.sort(key=lambda row: (row["language"], row["pattern_code"], row["relation"]))

    return {
        "schema_version": RECOMMENDATION_PROFILE_SCHEMA,
        "candidate_code": code,
        "card_id": value["card_id"],
        "card_version": value["card_version"],
        "truth_status": RECOMMENDATION_TRUTH_STATUS,
        "static_factors": normalized_static,
        "goal_affinities": normalized_affinities,
        "difficulty_cost": difficulty,
        **dimensions,
        "misconception_rules": rules,
        "bridge_explanations": bridges,
    }


def validate_request(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("invalid_request", "recommendation request must be an object")
    required = {"schema_version", "learner_id", "as_of", "limit", "weights", "dry_run"}
    if set(value) != required:
        _fail("invalid_request", "recommendation request fields are not exact")
    if value.get("schema_version") != RECOMMENDATION_REQUEST_SCHEMA:
        _fail("invalid_request", "recommendation request schema is unsupported")
    learner_id = value.get("learner_id")
    if not isinstance(learner_id, str) or not learner_id.strip() or len(learner_id) > 200:
        _fail("invalid_request", "learner_id must be a bounded non-empty string")
    as_of, _parsed = _timestamp(value.get("as_of"), "as_of")
    limit = value.get("limit")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 10:
        _fail("invalid_request", "limit must be an integer from 1 through 10")
    if value.get("dry_run") is not True:
        _fail("preview_only", "recommendation preview requires dry_run true")
    raw_weights = value.get("weights")
    if not isinstance(raw_weights, Mapping) or set(raw_weights) - set(FACTOR_NAMES):
        _fail("invalid_weights", "weights contain an unsupported factor")
    weights_bp = {
        name: _weight_basis_points(raw_weights.get(name, 1), "weights." + name)
        for name in FACTOR_NAMES
    }
    if not any(weights_bp.values()):
        _fail("invalid_weights", "at least one factor weight must be non-zero")
    return {
        "schema_version": RECOMMENDATION_REQUEST_SCHEMA,
        "learner_id": learner_id.strip(),
        "as_of": as_of,
        "limit": limit,
        "weights_bp": weights_bp,
        "weights": {name: _unit(weights_bp[name]) for name in FACTOR_NAMES},
        "dry_run": True,
    }


def _validate_profile_evidence_closure(
    profile: Mapping[str, Any], card: Mapping[str, Any]
) -> None:
    graph_refs = card.get("graph_refs")
    if not isinstance(graph_refs, Mapping):
        _fail("recommendation_content_mismatch", "Card graph reference closure is invalid")
    closure = set(graph_refs.get("source", [])) | set(graph_refs.get("claim", []))
    measures = list(profile["static_factors"].values()) + list(
        profile["goal_affinities"].values()
    ) + [profile["difficulty_cost"]]
    for measure in measures:
        if not set(measure["evidence_refs"]).issubset(closure):
            _fail(
                "recommendation_evidence_reference_mismatch",
                "recommendation evidence must resolve within the exact Card source and Claim closure",
            )


def validate_recommendation_catalog(
    *,
    index: Any,
    profile_documents: Mapping[str, Any],
    cards: Mapping[str, Mapping[str, Any]],
    claims: Mapping[str, Mapping[str, Any]],
    sources: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """Validate the complete authored catalog and return its canonical digest."""

    def closure_fail(message: str) -> None:
        _fail("recommendation_content_closure_invalid", message)

    def exact_reference_set(value: Any, label: str) -> set:
        if (
            not isinstance(value, list)
            or any(not isinstance(item, str) or not item for item in value)
            or len(value) != len(set(value))
        ):
            closure_fail("%s references are invalid" % label)
        return set(value)

    catalog_maps = {
        "profile document": profile_documents,
        "Card": cards,
        "Claim set": claims,
        "Source": sources,
    }
    for label, mapping in catalog_maps.items():
        if not isinstance(mapping, Mapping):
            closure_fail("recommendation %s catalog must be an object" % label)
        if any(not isinstance(key, str) for key in mapping):
            closure_fail("recommendation %s catalog keys must be strings" % label)
        if any(not isinstance(row, Mapping) for row in mapping.values()):
            closure_fail("recommendation %s catalog rows must be objects" % label)
    if any(
        not re.fullmatch(r"recommendations/c\d{2}\.json", path)
        for path in profile_documents
    ):
        closure_fail("recommendation profile document paths are invalid")
    if any(not re.fullmatch(r"C\d{2}", code) for code in cards) or any(
        not re.fullmatch(r"C\d{2}", code) for code in claims
    ):
        closure_fail("recommendation Card and Claim catalog keys are invalid")
    if any(not _SAFE_IDENTITY.fullmatch(source_id) for source_id in sources):
        closure_fail("recommendation Source catalog keys are invalid")

    if not isinstance(index, Mapping) or set(index) != {
        "schema_version",
        "policy_version",
        "profiles",
    }:
        closure_fail("recommendation profile index fields are not exact")
    if (
        index.get("schema_version")
        != "hapa.language.recommendation-profile-index.v1"
        or index.get("policy_version") != RECOMMENDATION_POLICY_VERSION
        or not isinstance(index.get("profiles"), list)
    ):
        closure_fail("recommendation profile index version is invalid")
    by_code: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    seen_paths = set()
    for entry in index["profiles"]:
        if not isinstance(entry, Mapping) or set(entry) != {
            "candidate_code",
            "path",
        }:
            closure_fail("recommendation profile index entry fields are not exact")
        code = entry.get("candidate_code")
        path = entry.get("path")
        if (
            not isinstance(code, str)
            or not re.fullmatch(r"C\d{2}", code)
            or not isinstance(path, str)
            or not re.fullmatch(r"recommendations/c\d{2}\.json", path)
            or path != "recommendations/%s.json" % code.lower()
            or code in by_code
            or path in seen_paths
            or path not in profile_documents
        ):
            closure_fail("recommendation profile index identity or path is invalid")
        try:
            profile = validate_recommendation_profile(profile_documents[path])
        except RecommendationError:
            closure_fail("indexed recommendation profile is invalid")
        by_code[code] = (path, profile)
        seen_paths.add(path)
    if seen_paths != set(profile_documents):
        closure_fail("recommendation profile documents must equal the indexed paths")
    if set(by_code) != set(cards) or set(by_code) != set(claims):
        closure_fail("recommendation catalog must cover every Card exactly once")

    global_identity_owners: Dict[str, str] = {}
    card_alias_owners: Dict[str, str] = {}
    catalog_aliases = {code.casefold() for code in cards}

    def register_global_identity(identity: Any, owner: str) -> str:
        if not isinstance(identity, str) or not _SAFE_IDENTITY.fullmatch(identity):
            closure_fail("recommendation %s global identity is invalid" % owner)
        if identity.casefold() in catalog_aliases:
            closure_fail("recommendation global identity collides with a Card alias")
        identity_key = identity.casefold()
        if identity_key in card_alias_owners:
            closure_fail("recommendation global identity collides with a Card alias")
        if identity_key in global_identity_owners:
            closure_fail(
                "recommendation global identity is duplicated across %s and %s"
                % (global_identity_owners[identity_key], owner)
            )
        global_identity_owners[identity_key] = owner
        return identity

    def register_card_alias(alias: str, code: str, card_owner: str) -> None:
        alias_key = alias.casefold()
        existing_alias = card_alias_owners.get(alias_key)
        if existing_alias is not None and existing_alias != code:
            closure_fail("recommendation Card aliases are not globally unique")
        existing_identity = global_identity_owners.get(alias_key)
        if existing_identity is not None and existing_identity != card_owner:
            closure_fail("recommendation Card alias collides with a global identity")
        card_alias_owners[alias_key] = code

    source_digests: Dict[str, str] = {}
    for source_id, source in sources.items():
        identity = source.get("identity") if isinstance(source, Mapping) else None
        if (
            not isinstance(identity, Mapping)
            or identity.get("global_id") != source_id
        ):
            closure_fail("recommendation Source identity does not match its registry key")
        register_global_identity(source_id, "Source %s" % source_id)
        source_digests[source_id] = digest(source)

    closure_projection = []
    normalized_profiles = {}
    for code in sorted(by_code):
        path, profile = by_code[code]
        card = cards[code]
        identity = card.get("identity") if isinstance(card, Mapping) else None
        if (
            not isinstance(identity, Mapping)
            or profile["candidate_code"] != code
            or profile["card_id"] != identity.get("global_id")
            or profile["card_version"] != identity.get("version")
        ):
            closure_fail("recommendation profile Card identity or version drifted")
        card_owner = "Card %s" % code
        card_global_id = register_global_identity(identity.get("global_id"), card_owner)
        native_id = identity.get("native_id")
        if not isinstance(native_id, str) or not _SAFE_IDENTITY.fullmatch(native_id):
            closure_fail("recommendation Card native identity is invalid")
        for alias in (code, code.lower(), card_global_id, native_id):
            register_card_alias(alias, code, card_owner)
        graph_refs = card.get("graph_refs")
        if not isinstance(graph_refs, Mapping):
            closure_fail("recommendation Card graph reference closure is invalid")
        card_claim_refs = exact_reference_set(
            graph_refs.get("claim"), "recommendation Card Claim"
        )
        card_source_refs = exact_reference_set(
            graph_refs.get("source"), "recommendation Card Source"
        )
        card_evidence_refs = exact_reference_set(
            graph_refs.get("evidence"), "recommendation Card evidence"
        )
        claim_document = claims[code]
        if (
            not isinstance(claim_document, Mapping)
            or set(claim_document) != {"schema_version", "card_code", "claims"}
            or claim_document.get("schema_version") != "hapa.language.claim-set.v1"
            or claim_document.get("card_code") != code
        ):
            closure_fail("recommendation Claim set does not bind the exact Card code")
        claim_set = claim_document.get("claims")
        if not isinstance(claim_set, list) or not claim_set:
            closure_fail("recommendation Card Claim closure is invalid")
        claim_ids = set()
        evidence_ids = set()
        normalized_claims = []
        for claim in claim_set:
            if not isinstance(claim, Mapping):
                closure_fail("recommendation Card Claim closure is invalid")
            claim_identity = claim.get("identity")
            claim_id = (
                claim_identity.get("global_id")
                if isinstance(claim_identity, Mapping)
                else None
            )
            if not isinstance(claim_id, str) or not claim_id:
                closure_fail("recommendation Claim identity is invalid")
            if claim_id in claim_ids:
                closure_fail("recommendation Claim identity is duplicated")
            register_global_identity(claim_id, "Claim %s" % code)
            claim_ids.add(claim_id)
            claim_evidence = claim.get("evidence", [])
            evidence_ids.update(
                exact_reference_set(claim_evidence, "recommendation Claim evidence")
            )
            facets = claim.get("validation_facets", [])
            if not isinstance(facets, list):
                closure_fail("recommendation Claim validation facets are invalid")
            for facet in facets:
                if not isinstance(facet, Mapping):
                    closure_fail("recommendation Claim facet evidence is invalid")
                evidence_ids.update(
                    exact_reference_set(
                        facet.get("evidence_ids"),
                        "recommendation Claim facet evidence",
                    )
                )
            normalized_claims.append((claim_id, copy.deepcopy(dict(claim))))
        if any(not isinstance(source_id, str) or source_id not in sources for source_id in evidence_ids):
            closure_fail("recommendation evidence source is missing from the registry")
        if card_claim_refs != claim_ids:
            closure_fail("recommendation Card Claim references do not equal the validated Claim closure")
        if card_source_refs != evidence_ids or card_evidence_refs != evidence_ids:
            closure_fail("recommendation Card Source and evidence references do not equal the validated evidence closure")
        closure = claim_ids | evidence_ids
        authored_refs = set()
        measures = list(profile["static_factors"].values()) + list(
            profile["goal_affinities"].values()
        ) + [profile["difficulty_cost"]]
        for measure in measures:
            authored_refs.update(measure["evidence_refs"])
        if authored_refs != closure:
            closure_fail("recommendation profile evidence does not equal its Card closure")
        if code == "C01":
            required_rules = {
                ("concept", "concept.distance_only_rule"),
                ("form", "form.deictic_series_selection"),
            }
            actual_rules = {
                (rule["error_domain"], rule["error_code"])
                for rule in profile["misconception_rules"]
            }
            if not required_rules.issubset(actual_rules):
                closure_fail("C01 golden-story misconception rules are missing")
        normalized_profiles[code] = profile
        closure_projection.append(
            {
                "candidate_code": code,
                "path": path,
                "card_id": profile["card_id"],
                "card_version": profile["card_version"],
                "evidence_refs": sorted(closure),
                "profile_digest": digest(profile),
                "card_digest": digest(card),
                "claims_digest": digest(
                    [claim for _claim_id, claim in sorted(normalized_claims)]
                ),
                "source_digests": [
                    {
                        "source_id": source_id,
                        "source_digest": source_digests[source_id],
                    }
                    for source_id in sorted(evidence_ids)
                ],
            }
        )
    catalog_projection = {
        "schema_version": "hapa.language.recommendation-catalog-closure.v1",
        "policy_version": RECOMMENDATION_POLICY_VERSION,
        "profiles": closure_projection,
    }
    return {
        "profiles": normalized_profiles,
        "catalog": catalog_projection,
        "catalog_digest": digest(catalog_projection),
    }


def _lesson_selection(
    value: Optional[Mapping[str, Any]], baseline_version: str
) -> Dict[str, Any]:
    if value is None:
        return {
            "version": baseline_version,
            "baseline_available": baseline_version,
            "proposal_id": None,
            "adaptation_label": "baseline",
            "later_learners_only": False,
            "proven_better": False,
            "linguistic_truth": False,
            "cultural_truth": False,
            "rank_effect": "none",
        }
    if not isinstance(value, Mapping):
        _fail("invalid_lesson_selection", "lesson selection must be an object")
    fields = {
        "version",
        "baseline_available",
        "proposal_id",
        "adaptation_label",
        "later_learners_only",
        "proven_better",
        "linguistic_truth",
        "cultural_truth",
    }
    if set(value) != fields:
        _fail("invalid_lesson_selection", "lesson selection fields are not exact")
    if (
        not isinstance(value.get("version"), str)
        or not _SAFE_IDENTITY.fullmatch(value["version"])
        or len(value["version"]) > 64
        or value.get("baseline_available") != baseline_version
        or value.get("adaptation_label")
        not in {"baseline", "adapted_from_aggregate_evidence"}
        or not isinstance(value.get("later_learners_only"), bool)
        or value.get("proven_better") is not False
        or value.get("linguistic_truth") is not False
        or value.get("cultural_truth") is not False
    ):
        _fail("invalid_lesson_selection", "lesson selection truth fields are invalid")
    proposal_id = value.get("proposal_id")
    if proposal_id is not None and (
        not isinstance(proposal_id, str)
        or not _SAFE_IDENTITY.fullmatch(proposal_id)
    ):
        _fail("invalid_lesson_selection", "lesson selection proposal_id is invalid")
    adapted = value["adaptation_label"] == "adapted_from_aggregate_evidence"
    if adapted != value["later_learners_only"] or adapted != (proposal_id is not None):
        _fail("invalid_lesson_selection", "lesson selection adaptation fields disagree")
    if not adapted and value["version"] != baseline_version:
        _fail("invalid_lesson_selection", "baseline lesson selection must use the exact baseline version")
    if adapted and value["version"] == baseline_version:
        _fail("invalid_lesson_selection", "adapted lesson selection must bind a distinct reviewed version")
    result = copy.deepcopy(dict(value))
    result["rank_effect"] = "none"
    return result


def policy() -> Dict[str, Any]:
    body = {
        "schema_version": "hapa.language.recommendation-policy-projection.v1",
        "policy_version": RECOMMENDATION_POLICY_VERSION,
        "factor_count": 12,
        "factors": list(FACTOR_NAMES),
        "default_weight": 1.0,
        "weight_range": [0.0, 2.0],
        "weight_precision": 4,
        "arithmetic": "integer_basis_points_half_up",
        "unknown_policy": {
            "value": 0.5,
            "uncertainty": 1.0,
            "interval": [0.0, 1.0],
        },
        "obligation_lanes": ["review", "misconception", "evidence_gap"],
        "ordering": "evidence_obligation_before_adjustable_growth_utility",
        "tie_break": "candidate_code_ascending",
        "as_of": "caller_supplied_canonical_utc_required",
        "persistence": "preview_only_never_stored",
        "known_languages": "all_exact_profile_label_matches_unranked_no_pivot",
        "lesson_selection": "display_only_never_changes_rank",
        "truth_status": RECOMMENDATION_TRUTH_STATUS,
        "excluded_inputs": list(EXCLUDED_INPUTS),
    }
    body["policy_digest"] = digest(body)
    return body


def _history_rows(
    value: Any, identity_field: str, error_code: str, label: str
) -> List[Mapping[str, Any]]:
    if isinstance(value, (str, bytes, Mapping)):
        _fail(error_code, "%s history must be a collection of objects" % label)
    try:
        rows = list(value)
    except (TypeError, ValueError):
        _fail(error_code, "%s history must be a collection of objects" % label)
    seen = set()
    for row in rows:
        if not isinstance(row, Mapping):
            _fail(error_code, "%s history rows must be objects" % label)
        identity = row.get(identity_field)
        if (
            not isinstance(identity, str)
            or not _SAFE_IDENTITY.fullmatch(identity)
        ):
            _fail(error_code, "%s history identity is invalid" % label)
        if identity in seen:
            _fail(error_code, "%s history identity is duplicated" % label)
        seen.add(identity)
    return rows


def _history_codes(
    value: Any,
    error_code: str,
    label: str,
    *,
    pattern: re.Pattern[str] = _SAFE_CODE,
) -> List[str]:
    if (
        not isinstance(value, list)
        or len(value) > 64
        or any(
            not isinstance(code, str) or not pattern.fullmatch(code)
            for code in value
        )
        or len(value) != len(set(value))
    ):
        _fail(error_code, "%s codes must be unique, safe, and bounded" % label)
    return list(value)


def _practice_retention(item: Mapping[str, Any]) -> Mapping[str, Any]:
    if "retention" in item:
        _fail(
            "invalid_practice_history",
            "legacy and safe practice retention shapes must not coexist",
        )
    retention = item.get("retention_status")
    if not isinstance(retention, Mapping) or set(retention) != _RETENTION_FIELDS:
        _fail(
            "invalid_practice_history",
            "stored practice retention_status fields are not exact",
        )
    policy_name = retention.get("policy")
    withdrawal = retention.get("withdrawal_state")
    delete_after = retention.get("delete_after")
    if policy_name not in _RETENTION_POLICIES or withdrawal not in _WITHDRAWAL_STATES:
        _fail("invalid_practice_history", "stored practice retention_status is invalid")
    if policy_name == "local_until_deleted":
        if delete_after is not None:
            _fail("invalid_practice_history", "local-until-deleted retention cannot set delete_after")
    else:
        try:
            _timestamp(delete_after, "stored practice retention delete_after")
        except RecommendationError:
            _fail("invalid_practice_history", "stored practice retention delete_after is invalid")
    return retention


def _history_unit(value: Any, error_code: str, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, Decimal))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        _fail(error_code, "%s must be a finite unit number" % label)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        _fail(error_code, "%s must be a finite unit number" % label)
    if not number.is_finite() or number < 0 or number > 1:
        _fail(error_code, "%s must be within [0,1]" % label)
    return float(number)


def _lesson_dimensions(value: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(value, Mapping) or set(value) != set(LESSON_DIMENSIONS):
        _fail(
            "invalid_lesson_history",
            "stored lesson dimensions must contain the exact lesson dimensions",
        )
    result: Dict[str, Dict[str, Any]] = {}
    for name in LESSON_DIMENSIONS:
        raw = value[name]
        if not isinstance(raw, Mapping) or set(raw) != _LESSON_DIMENSION_FIELDS:
            _fail(
                "invalid_lesson_history",
                "stored lesson dimension fields are not exact",
            )
        status = raw.get("status")
        observations = raw.get("observations")
        if (
            status not in {"observed", "unobserved"}
            or isinstance(observations, bool)
            or not isinstance(observations, int)
            or observations < 0
        ):
            _fail("invalid_lesson_history", "stored lesson dimension status is invalid")
        evidence_fields = (
            raw.get("latest_value"),
            raw.get("latest_evidence_strength"),
            raw.get("latest_source"),
            raw.get("latest_stage_id"),
        )
        if status == "unobserved":
            if observations != 0 or any(field is not None for field in evidence_fields):
                _fail("invalid_lesson_history", "unobserved lesson dimension contains evidence")
        else:
            if (
                observations < 1
                or raw.get("latest_source") not in _LESSON_EVIDENCE_SOURCES
                or raw.get("latest_stage_id") not in LESSON_STAGE_IDS
            ):
                _fail("invalid_lesson_history", "observed lesson dimension evidence is invalid")
            _history_unit(
                raw.get("latest_value"),
                "invalid_lesson_history",
                "stored lesson dimension latest_value",
            )
            _history_unit(
                raw.get("latest_evidence_strength"),
                "invalid_lesson_history",
                "stored lesson dimension latest_evidence_strength",
            )
        result[name] = copy.deepcopy(dict(raw))
    return result


def _lesson_trace_dimensions(value: Any) -> List[str]:
    if not isinstance(value, Mapping) or set(value) - set(LESSON_DIMENSIONS):
        _fail("invalid_lesson_history", "stored lesson trace dimensions are invalid")
    observed = []
    for name, raw in value.items():
        if not isinstance(raw, Mapping) or set(raw) != {
            "value",
            "evidence_strength",
            "source",
        }:
            _fail("invalid_lesson_history", "stored lesson trace dimension fields are not exact")
        _history_unit(
            raw.get("value"),
            "invalid_lesson_history",
            "stored lesson trace dimension value",
        )
        _history_unit(
            raw.get("evidence_strength"),
            "invalid_lesson_history",
            "stored lesson trace dimension evidence_strength",
        )
        if raw.get("source") not in _LESSON_EVIDENCE_SOURCES:
            _fail("invalid_lesson_history", "stored lesson trace evidence source is invalid")
        observed.append(
            "conceptual_interpretation" if name == "interpretation" else name
        )
    return observed


def _lesson_trace_row(
    value: Any,
    *,
    lesson_id: str,
    index: int,
    started: datetime,
    completed: Optional[datetime],
    previous_at: Optional[datetime],
) -> Tuple[Dict[str, Any], List[str], datetime]:
    if not isinstance(value, Mapping) or set(value) != _LESSON_TRACE_FIELDS:
        _fail("invalid_lesson_history", "stored lesson trace fields are not exact")
    stage_id = LESSON_STAGE_IDS[index]
    expected_trace_id = "urn:hapa:language:lesson-trace:" + str(
        uuid.uuid5(uuid.NAMESPACE_URL, "%s:%d:%s" % (lesson_id, index, stage_id))
    )
    if (
        value.get("trace_id") != expected_trace_id
        or value.get("stage_id") != stage_id
        or isinstance(value.get("stage_index"), bool)
        or value.get("stage_index") != index
    ):
        _fail("invalid_lesson_history", "stored lesson trace identity or order is invalid")
    try:
        observed_text, observed_at = _timestamp(
            value.get("observed_at"), "stored lesson trace time"
        )
    except RecommendationError:
        _fail("invalid_lesson_history", "stored lesson trace time is invalid")
    if (
        observed_at < started
        or (completed is not None and observed_at > completed)
        or (previous_at is not None and observed_at < previous_at)
    ):
        _fail("invalid_lesson_history", "stored lesson trace time is inconsistent")
    outcome = value.get("outcome")
    if outcome not in _LESSON_OUTCOMES:
        _fail("invalid_lesson_history", "stored lesson trace outcome is invalid")
    observed_dimensions = _lesson_trace_dimensions(value.get("dimensions"))
    form_errors = _history_codes(
        value.get("form_errors"),
        "invalid_lesson_history",
        "stored lesson form_errors",
        pattern=_LESSON_SAFE_CODE,
    )
    concept_errors = _history_codes(
        value.get("concept_errors"),
        "invalid_lesson_history",
        "stored lesson concept_errors",
        pattern=_LESSON_SAFE_CODE,
    )
    if len(form_errors) > 20 or len(concept_errors) > 20:
        _fail("invalid_lesson_history", "stored lesson error codes exceed the canonical bound")
    if set(form_errors) & set(concept_errors):
        _fail(
            "invalid_lesson_history",
            "stored lesson error codes cannot cross form and concept domains",
        )
    response_language = value.get("response_language")
    if response_language is not None and (
        not isinstance(response_language, str)
        or not _SAFE_LANGUAGE.fullmatch(response_language)
    ):
        _fail("invalid_lesson_history", "stored lesson response language is invalid")
    contribution_intent = value.get("contribution_intent")
    if contribution_intent is not None and (
        stage_id != "contribution_invitation"
        or contribution_intent not in _LESSON_CONTRIBUTION_INTENTS
    ):
        _fail("invalid_lesson_history", "stored lesson contribution intent is invalid")
    if outcome == "skipped" and (
        observed_dimensions
        or form_errors
        or concept_errors
        or response_language is not None
        or contribution_intent is not None
    ):
        _fail("invalid_lesson_history", "skipped lesson trace cannot claim evidence or intent")
    if value.get("privacy_class") != "private_learner" or value.get("export_class") != "never":
        _fail("invalid_lesson_history", "stored lesson trace custody is invalid")
    row = copy.deepcopy(dict(value))
    row["observed_at"] = observed_text
    return row, observed_dimensions, observed_at


def _valid_practices(
    practices: Iterable[Mapping[str, Any]],
    learner_id: Optional[str],
    card_id: Optional[str],
    as_of: datetime,
) -> List[Dict[str, Any]]:
    result = []
    for item in practices:
        retention = _practice_retention(item)
        if retention["withdrawal_state"] in {
            "withdrawn",
            "deleted",
            "deletion_requested",
        }:
            continue
        if item.get("schema_version") != PRACTICE_SCHEMA:
            _fail("invalid_practice_history", "stored practice schema is invalid")
        if item.get("stage") not in TRAJECTORY_STAGES:
            _fail("invalid_practice_history", "stored practice stage is invalid")
        try:
            observed_at, parsed = _timestamp(item.get("observed_at"), "stored practice observed_at")
        except RecommendationError:
            _fail("invalid_practice_history", "stored practice time is invalid")
        if parsed > as_of:
            continue
        mastery = item.get("mastery")
        if not isinstance(mastery, Mapping) or any(
            name not in MASTERY_DIMENSIONS for name in mastery
        ) or not set(CORE_MASTERY_DIMENSIONS).issubset(mastery):
            _fail("invalid_practice_history", "stored practice mastery is invalid")
        normalized_mastery: Dict[str, Dict[str, Any]] = {}
        for name, raw in mastery.items():
            if not isinstance(raw, Mapping) or set(raw) != _MASTERY_FIELDS:
                _fail("invalid_practice_history", "stored practice mastery fields are not exact")
            source = raw.get("evidence_source")
            observed = raw.get("observed")
            source_stage = raw.get("source_stage")
            if (
                source not in EVIDENCE_SOURCES
                or not isinstance(observed, bool)
                or raw.get("mastery_claimed") is not False
                or source_stage not in TRAJECTORY_STAGES
            ):
                _fail("invalid_practice_history", "stored practice mastery evidence is invalid")
            strength_bp = _unit_basis_points(
                raw.get("evidence_strength"),
                "mastery.%s.evidence_strength" % name,
            )
            uncertainty_bp = _unit_basis_points(
                raw.get("uncertainty"), "mastery.%s.uncertainty" % name
            )
            if observed:
                if (
                    raw.get("value") is None
                    or strength_bp <= 0
                    or source == "unobserved"
                ):
                    _fail(
                        "invalid_practice_history",
                        "observed practice mastery evidence is inconsistent",
                    )
                value = _unit(
                    _unit_basis_points(raw.get("value"), "mastery.%s.value" % name)
                )
            else:
                if (
                    raw.get("value") is not None
                    or strength_bp != 0
                    or source != "unobserved"
                    or uncertainty_bp != 10000
                ):
                    _fail(
                        "invalid_practice_history",
                        "unobserved practice mastery evidence is inconsistent",
                    )
                value = None
            normalized_mastery[name] = {
                "value": value,
                "evidence_strength": _unit(strength_bp),
                "evidence_source": source,
                "uncertainty": _unit(uncertainty_bp),
                "source_stage": source_stage,
                "observed": observed,
                "mastery_claimed": False,
            }
        feedback = item.get("feedback")
        if not isinstance(feedback, Mapping) or set(feedback) != {
            "codes",
            "form_errors",
            "concept_errors",
        }:
            _fail("invalid_practice_history", "stored practice feedback fields are not exact")
        for field in ("codes", "form_errors", "concept_errors"):
            _history_codes(
                feedback.get(field),
                "invalid_practice_history",
                "stored practice feedback.%s" % field,
            )
        if set(feedback["form_errors"]) & set(feedback["concept_errors"]):
            _fail(
                "invalid_practice_history",
                "stored practice error codes cannot cross form and concept domains",
            )
        if (
            learner_id is not None
            and item.get("learner_id") != learner_id
        ) or (card_id is not None and item.get("card_id") != card_id):
            continue
        row = copy.deepcopy(dict(item))
        row["mastery"] = normalized_mastery
        row["observed_at"] = observed_at
        row["_observed_at"] = parsed
        result.append(row)
    result.sort(key=lambda row: (row["_observed_at"], str(row.get("event_id", ""))))
    return result


def _card_lessons(
    lessons: Iterable[Mapping[str, Any]],
    learner_id: Optional[str],
    code: Optional[str],
    as_of: datetime,
) -> List[Dict[str, Any]]:
    rows = []
    for item in lessons:
        stored_learner = item.get("learner_id")
        stored_code = item.get("candidate_code")
        if (
            not isinstance(stored_learner, str)
            or not stored_learner.strip()
            or len(stored_learner) > 200
            or not isinstance(stored_code, str)
            or not re.fullmatch(r"C\d{2}", stored_code)
        ):
            _fail("invalid_lesson_history", "stored lesson scope is invalid")
        if (
            learner_id is not None and stored_learner != learner_id
        ) or (code is not None and stored_code != code):
            continue
        status = item.get("status")
        if status not in {"active", "completed"}:
            _fail("invalid_lesson_history", "stored lesson status is invalid")
        try:
            started_text, started = _timestamp(
                item.get("started_at"), "stored lesson started_at"
            )
        except RecommendationError:
            _fail("invalid_lesson_history", "stored lesson start time is invalid")
        if started > as_of:
            continue
        row = copy.deepcopy(dict(item))
        row["started_at"] = started_text
        row["dimensions"] = _lesson_dimensions(row.get("dimensions"))

        completion_value = row.get("completed_at")
        review_value = row.get("review_due_at")
        quality = row.get("completion_quality")
        completed: Optional[datetime] = None
        review_due: Optional[datetime] = None
        if status == "completed":
            if quality not in {
                "completed_with_evidence",
                "completed_with_evidence_gaps",
            }:
                _fail("invalid_lesson_history", "completed lesson quality is invalid")
            try:
                completion_text, completed = _timestamp(
                    completion_value, "stored lesson completed_at"
                )
            except RecommendationError:
                _fail("invalid_lesson_history", "completed lesson time is invalid")
            try:
                review_text, review_due = _timestamp(
                    review_value, "stored lesson review_due_at"
                )
            except RecommendationError:
                _fail("invalid_review_schedule", "completed lesson review schedule is invalid")
            if not started <= completed <= review_due:
                _fail("invalid_lesson_history", "completed lesson timestamps are inconsistent")
            row["completed_at"] = completion_text
            row["review_due_at"] = review_text
        elif any(
            value is not None for value in (completion_value, review_value, quality)
        ):
            _fail("invalid_lesson_history", "active lesson contains completion fields")

        trace = row.get("stage_trace", [])
        sequence = row.get("sequence")
        step_index = row.get("step_index")
        if (
            not isinstance(trace, list)
            or len(trace) > len(LESSON_STAGE_IDS)
            or sequence != list(LESSON_STAGE_IDS)
            or isinstance(step_index, bool)
            or not isinstance(step_index, int)
            or step_index < 0
            or step_index > len(LESSON_STAGE_IDS)
            or len(trace) != step_index
            or row.get("current_stage_id")
            != (
                LESSON_STAGE_IDS[step_index]
                if step_index < len(LESSON_STAGE_IDS)
                else None
            )
            or (status == "completed" and step_index != len(LESSON_STAGE_IDS))
        ):
            _fail("invalid_lesson_history", "stored lesson stage trace state is invalid")
        bounded_trace = []
        bounded_trace_times: List[datetime] = []
        trace_times: List[datetime] = []
        observed_dimensions = set()
        previous_trace_at: Optional[datetime] = None
        for index, step in enumerate(trace):
            bounded, observed, step_at = _lesson_trace_row(
                step,
                lesson_id=str(row.get("lesson_id")),
                index=index,
                started=started,
                completed=completed,
                previous_at=previous_trace_at,
            )
            previous_trace_at = step_at
            trace_times.append(step_at)
            if step_at <= as_of:
                bounded_trace.append(bounded)
                bounded_trace_times.append(step_at)
                observed_dimensions.update(observed)
        row["stage_trace"] = bounded_trace

        last_step: Optional[datetime] = None
        last_step_value = row.get("last_step_at")
        if trace:
            try:
                last_step_text, last_step = _timestamp(
                    last_step_value, "stored lesson last_step_at"
                )
            except RecommendationError:
                _fail("invalid_lesson_history", "stored lesson last-step time is invalid")
            if last_step != trace_times[-1]:
                _fail("invalid_lesson_history", "stored lesson last-step time does not match its trace")
            row["last_step_at"] = last_step_text
        elif last_step_value is not None:
            _fail("invalid_lesson_history", "stored lesson without a trace cannot set last_step_at")

        row["dimensions"] = {
            name: {
                "status": "observed"
                if (
                    "conceptual_interpretation"
                    if name == "interpretation"
                    else name
                )
                in observed_dimensions
                else "unobserved"
            }
            for name in EVIDENCE_DIMENSIONS
        }
        if completed is not None and completed > as_of:
            row["status"] = "active"
            row["completed_at"] = None
            row["review_due_at"] = None
            row["completion_quality"] = None
            row["_sort_at"] = bounded_trace_times[-1] if bounded_trace_times else started
        else:
            row["_sort_at"] = completed or (
                bounded_trace_times[-1] if bounded_trace_times else started
            )
        rows.append(row)
    rows.sort(
        key=lambda row: (
            row["_sort_at"],
            str(row.get("lesson_id") or ""),
        )
    )
    return rows


def _dimension_observed(row: Any) -> bool:
    return isinstance(row, Mapping) and row.get("observed") is True


def _review_lane(
    lessons: Sequence[Mapping[str, Any]],
    practices: Sequence[Mapping[str, Any]],
    required_dimensions: Sequence[str],
    as_of: datetime,
) -> Tuple[int, Optional[str], List[Dict[str, Any]]]:
    pending = []
    for lesson in lessons:
        if lesson.get("status") != "completed":
            continue
        due_value = lesson.get("review_due_at")
        try:
            due_at, due = _timestamp(due_value, "stored review_due_at")
        except RecommendationError:
            _fail("invalid_review_schedule", "stored delayed-review schedule is invalid")
        satisfied_at = None
        for practice in practices:
            if practice["_observed_at"] < due:
                continue
            if practice.get("stage") not in {"delayed_recall", "spontaneous_use"}:
                continue
            mastery = practice.get("mastery")
            if isinstance(mastery, Mapping) and any(
                _dimension_observed(mastery.get(name)) for name in required_dimensions
            ):
                satisfied_at = practice["observed_at"]
                break
        if satisfied_at is None:
            pending.append(
                {
                    "due_at": due_at,
                    "_due": due,
                    "status": "unsatisfied",
                    "satisfaction_rule": "later_same_card_delayed_recall_or_spontaneous_use_with_required_dimension",
                }
            )
    if not pending:
        return 0, None, []
    pending.sort(key=lambda row: row["_due"])
    earliest_text = pending[0]["due_at"]
    earliest = pending[0]["_due"]
    if earliest <= as_of:
        level = 3
    elif earliest - as_of <= timedelta(hours=24):
        level = 2
    elif earliest - as_of <= timedelta(days=7):
        level = 1
    else:
        level = 0
    for row in pending:
        row.pop("_due", None)
    return level, earliest_text, pending


def _observes_resolution(practice: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    feedback = practice.get("feedback")
    codes = feedback.get("codes", []) if isinstance(feedback, Mapping) else []
    if rule["resolution_feedback_code"] not in codes:
        return False
    mastery = practice.get("mastery")
    dimension = mastery.get(rule["mapped_dimension"]) if isinstance(mastery, Mapping) else None
    if not _dimension_observed(dimension):
        return False
    source = dimension.get("evidence_source") if isinstance(dimension, Mapping) else None
    return practice.get("stage") == "delayed_recall" or source in {
        "verified_retest",
        "delayed_recall",
    }


def _error_occurrences(
    lessons: Sequence[Mapping[str, Any]], practices: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    rows = []
    for practice in practices:
        feedback = practice.get("feedback")
        if not isinstance(feedback, Mapping):
            _fail("invalid_practice_history", "stored practice feedback is invalid")
        for domain, field in (("form", "form_errors"), ("concept", "concept_errors")):
            codes = _history_codes(
                feedback.get(field),
                "invalid_practice_history",
                "stored practice %s" % field,
            )
            for code in codes:
                rows.append(
                    {
                        "domain": domain,
                        "code": code,
                        "at": practice["_observed_at"],
                        "at_text": practice["observed_at"],
                        "basis": "practice_feedback",
                    }
                )
    for lesson in lessons:
        trace = lesson.get("stage_trace")
        if not isinstance(trace, list):
            continue
        for step in trace:
            if not isinstance(step, Mapping):
                continue
            try:
                at_text, at = _timestamp(step.get("observed_at"), "stored lesson trace time")
            except RecommendationError:
                _fail("invalid_lesson_history", "stored lesson trace time is invalid")
            for domain, field in (("form", "form_errors"), ("concept", "concept_errors")):
                codes = _history_codes(
                    step.get(field),
                    "invalid_lesson_history",
                    "stored lesson %s" % field,
                    pattern=_LESSON_SAFE_CODE,
                )
                for code in codes:
                    rows.append(
                        {
                            "domain": domain,
                            "code": code,
                            "at": at,
                            "at_text": at_text,
                            "basis": "lesson_stage_trace",
                        }
                    )
    rows.sort(key=lambda row: (row["at"], row["domain"], row["code"], row["basis"]))
    return rows


def _misconception_lane(
    profile: Mapping[str, Any],
    lessons: Sequence[Mapping[str, Any]],
    practices: Sequence[Mapping[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
    known_languages: Sequence[str],
) -> Tuple[int, List[Dict[str, Any]], bool]:
    rule_by_key = {
        (rule["error_domain"], rule["error_code"]): rule
        for rule in profile["misconception_rules"]
    }
    open_errors = []
    for occurrence in _error_occurrences(lessons, practices):
        rule = rule_by_key.get((occurrence["domain"], occurrence["code"]))
        resolved = False
        if rule is not None:
            resolved = any(
                practice["_observed_at"] > occurrence["at"]
                and _observes_resolution(practice, rule)
                for practice in practices
            )
        if not resolved:
            open_errors.append(
                {
                    "domain": occurrence["domain"],
                    "code": occurrence["code"],
                    "occurrences": 1,
                    "resolution_status": (
                        "open" if rule is not None else "resolution_rule_missing"
                    ),
                    "resolution_feedback_code": (
                        rule["resolution_feedback_code"] if rule is not None else None
                    ),
                    "mapped_dimension": rule["mapped_dimension"] if rule is not None else None,
                    "social_risk_prior": (
                        _unit(rule["social_risk_prior_bp"]) if rule is not None else None
                    ),
                }
            )
    grouped: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in open_errors:
        key = (row["domain"], row["code"], row["resolution_status"])
        if key not in grouped:
            grouped[key] = row
        else:
            grouped[key]["occurrences"] += 1
    visible = [grouped[key] for key in sorted(grouped)]
    known = set(known_languages)
    interference = any(
        hypothesis.get("status") not in {"rejected", "withdrawn"}
        and any(
            pattern.get("language") in known
            and pattern.get("relation") == "possible_interference"
            for pattern in hypothesis.get("known_language_patterns", [])
            if isinstance(pattern, Mapping)
        )
        for hypothesis in hypotheses
    )
    concept_counts = [row["occurrences"] for row in visible if row["domain"] == "concept"]
    form_counts = [row["occurrences"] for row in visible if row["domain"] == "form"]
    high_social_risk = any(
        row.get("social_risk_prior") is not None and row["social_risk_prior"] >= 0.75
        for row in visible
    )
    if any(count >= 2 for count in concept_counts) or high_social_risk:
        level = 3
    elif concept_counts or any(count >= 2 for count in form_counts) or interference:
        level = 2
    elif form_counts:
        level = 1
    else:
        level = 0
    return level, visible, interference


def _evidence_lane(
    lessons: Sequence[Mapping[str, Any]],
    practices: Sequence[Mapping[str, Any]],
    required_dimensions: Sequence[str],
) -> Tuple[int, List[str]]:
    if not lessons and not practices:
        return 0, []
    latest = lessons[-1] if lessons else {}
    dimensions = latest.get("dimensions") if isinstance(latest.get("dimensions"), Mapping) else {}
    normalized_dimensions = dict(dimensions)
    if (
        "conceptual_interpretation" not in normalized_dimensions
        and "interpretation" in normalized_dimensions
    ):
        normalized_dimensions["conceptual_interpretation"] = normalized_dimensions[
            "interpretation"
        ]
    latest_mastery: Dict[str, Mapping[str, Any]] = {}
    for practice in practices:
        mastery = practice.get("mastery")
        if not isinstance(mastery, Mapping):
            continue
        for name, row in mastery.items():
            if name in EVIDENCE_DIMENSIONS and _dimension_observed(row):
                latest_mastery[name] = row
    missing = [
        name
        for name in required_dimensions
        if not (
            (
                isinstance(normalized_dimensions.get(name), Mapping)
                and normalized_dimensions[name].get("status") == "observed"
            )
            or _dimension_observed(latest_mastery.get(name))
        )
    ]
    completion_gaps = (
        latest.get("status") == "completed"
        and latest.get("completion_quality") == "completed_with_evidence_gaps"
    )
    if (latest.get("status") == "completed" or practices) and (
        missing or completion_gaps
    ):
        return 2, missing
    high_uncertainty = any(
        isinstance(latest_mastery.get(name), Mapping)
        and isinstance(latest_mastery[name].get("uncertainty"), (int, float))
        and not isinstance(latest_mastery[name].get("uncertainty"), bool)
        and latest_mastery[name]["uncertainty"] >= 0.75
        for name in required_dimensions
    )
    if latest.get("status") == "active" or high_uncertainty:
        return 1, missing
    return 0, missing


def _measure_row(
    *,
    name: str,
    value_bp: int,
    uncertainty_bp: int,
    weight_bp: int,
    basis: str,
    provenance: Sequence[str],
    truth_status: str,
    review_status: str,
) -> Dict[str, Any]:
    effective = 10000 - value_bp if name == "interaction_cost" else value_bp
    lower_bp = _round_div(value_bp * (10000 - uncertainty_bp), 10000)
    upper_bp = value_bp + _round_div(
        (10000 - value_bp) * uncertainty_bp, 10000
    )
    interval = [_unit(lower_bp), _unit(upper_bp)]
    if name == "interaction_cost":
        interval = [_unit(10000 - upper_bp), _unit(10000 - lower_bp)]
    contribution_numerator = weight_bp * effective
    return {
        "name": name,
        "value": _unit(value_bp),
        "uncertainty": _unit(uncertainty_bp),
        "interval": interval,
        "weight": _unit(weight_bp),
        "effective_value": _unit(effective),
        "contribution": contribution_numerator,
        "basis": basis,
        "provenance": list(provenance),
        "truth_status": truth_status,
        "review_status": review_status,
        "evidence_debt": (
            "full_uncertainty_unknown"
            if uncertainty_bp == 10000
            else "review_required"
            if review_status in {"review_required", "unreviewed"}
            else "uncertainty_present"
            if uncertainty_bp > 0
            else "none"
        ),
        "_effective_bp": effective,
    }


def _dynamic_factors(
    profile: Mapping[str, Any],
    card: Mapping[str, Any],
    goals: Sequence[str],
    practices: Sequence[Mapping[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
    known_languages: Sequence[str],
    misconception_level: int,
    weights_bp: Mapping[str, int],
) -> List[Dict[str, Any]]:
    rows = []
    for name in STATIC_FACTOR_NAMES:
        measure = profile["static_factors"][name]
        value_bp = measure["value_bp"]
        uncertainty_bp = measure["uncertainty_bp"]
        basis = measure["basis"]
        provenance = measure["evidence_refs"]
        if name == "transfer_risk":
            interference_bp = 0
            known = set(known_languages)
            for hypothesis in hypotheses:
                for pattern in hypothesis.get("known_language_patterns", []):
                    if (
                        isinstance(pattern, Mapping)
                        and pattern.get("language") in known
                        and pattern.get("relation") == "possible_interference"
                    ):
                        confidence = hypothesis.get("confidence")
                        if (
                            isinstance(confidence, (int, float))
                            and not isinstance(confidence, bool)
                            and math.isfinite(float(confidence))
                            and 0 <= confidence <= 1
                        ):
                            interference_bp = max(
                                interference_bp,
                                _unit_basis_points(
                                    confidence, "transfer_hypothesis.confidence"
                                ),
                            )
            value_bp = max(value_bp, _round_div(misconception_level * 10000, 3), interference_bp)
            basis = "maximum_of_authored_transfer_prior_open_misconception_and_current_interference"
            provenance = list(provenance) + ["private_coded_error_and_hypothesis_projection"]
        rows.append(
            _measure_row(
                name=name,
                value_bp=value_bp,
                uncertainty_bp=uncertainty_bp,
                weight_bp=weights_bp[name],
                basis=basis,
                provenance=provenance,
                truth_status=RECOMMENDATION_TRUTH_STATUS,
                review_status=measure["review_status"],
            )
        )

    affinity_rows = [profile["goal_affinities"][goal] for goal in goals if goal in GOAL_NAMES]
    if affinity_rows:
        selected = max(affinity_rows, key=lambda row: (row["value_bp"], -row["uncertainty_bp"], row["basis"]))
        personal = (
            selected["value_bp"],
            selected["uncertainty_bp"],
            selected["basis"],
            selected["evidence_refs"],
            selected["review_status"],
        )
    else:
        personal = (
            5000,
            10000,
            "unknown_no_selected_supported_goal",
            ["neutral_full_uncertainty"],
            "not_applicable_unknown",
        )
    rows.append(
        _measure_row(
            name="personal_relevance",
            value_bp=personal[0],
            uncertainty_bp=personal[1],
            weight_bp=weights_bp["personal_relevance"],
            basis=personal[2],
            provenance=personal[3],
            truth_status=RECOMMENDATION_TRUTH_STATUS,
            review_status=personal[4],
        )
    )

    retention_measure = None
    for practice in reversed(practices):
        mastery = practice.get("mastery")
        row = mastery.get("retention") if isinstance(mastery, Mapping) else None
        if isinstance(row, Mapping) and row.get("observed") is True:
            value = row.get("value")
            uncertainty = row.get("uncertainty")
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and isinstance(uncertainty, (int, float))
                and not isinstance(uncertainty, bool)
                and math.isfinite(float(value))
                and math.isfinite(float(uncertainty))
                and 0 <= value <= 1
                and 0 <= uncertainty <= 1
            ):
                retention_measure = (
                    10000
                    - _unit_basis_points(value, "mastery.retention.value"),
                    _unit_basis_points(
                        uncertainty, "mastery.retention.uncertainty"
                    ),
                )
                break
    if retention_measure is None:
        retention_measure = (5000, 10000)
        retention_basis = "unknown_no_observed_retention"
        retention_provenance = ["neutral_full_uncertainty"]
    else:
        retention_basis = "one_minus_latest_same_card_observed_retention"
        retention_provenance = ["private_coded_retention_observation"]
    rows.append(
        _measure_row(
            name="retention_gain",
            value_bp=retention_measure[0],
            uncertainty_bp=retention_measure[1],
            weight_bp=weights_bp["retention_gain"],
            basis=retention_basis,
            provenance=retention_provenance,
            truth_status="private_observation_not_mastery_claim",
            review_status="not_applicable_private_observation",
        )
    )

    bridge_candidates = []
    known = set(known_languages)
    for hypothesis in hypotheses:
        confidence = hypothesis.get("confidence")
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not math.isfinite(float(confidence))
            or not 0 <= confidence <= 1
        ):
            _fail("invalid_trajectory_confidence", "stored trajectory confidence is outside [0,1]")
        confidence_bp = _unit_basis_points(
            confidence, "transfer_hypothesis.confidence"
        )
        for pattern in hypothesis.get("known_language_patterns", []):
            coefficient = (
                RELATION_COEFFICIENT_BP.get(pattern.get("relation"))
                if isinstance(pattern, Mapping) and pattern.get("language") in known
                else None
            )
            if coefficient is not None:
                bridge_candidates.append((_round_div(coefficient * confidence_bp, 10000), confidence_bp))
    if bridge_candidates:
        bridge_value, bridge_confidence = max(bridge_candidates)
        bridge_uncertainty = 10000 - bridge_confidence
        bridge_basis = "current_nonterminal_relation_coefficient_times_confidence"
        bridge_provenance = ["private_revisable_hypothesis_projection"]
    else:
        bridge_value, bridge_uncertainty = 5000, 10000
        bridge_basis = "unknown_no_valid_current_bridge"
        bridge_provenance = ["neutral_full_uncertainty"]
    rows.append(
        _measure_row(
            name="bridge_strength",
            value_bp=bridge_value,
            uncertainty_bp=bridge_uncertainty,
            weight_bp=weights_bp["bridge_strength"],
            basis=bridge_basis,
            provenance=bridge_provenance,
            truth_status="revisable_hypothesis_not_personal_fact",
            review_status="not_applicable_revisable_hypothesis",
        )
    )

    duration = card.get("lesson", {}).get("duration_minutes") if isinstance(card.get("lesson"), Mapping) else None
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(float(duration)):
        duration_delta_bp = int(
            ((Decimal(str(duration)) - Decimal(3)) * Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        duration_cost = max(
            0, min(10000, _round_div(duration_delta_bp, 7))
        )
    else:
        duration_cost = 5000
    difficulty = profile["difficulty_cost"]
    interaction_value = _round_div(duration_cost + difficulty["value_bp"], 2)
    interaction_uncertainty = _round_div(difficulty["uncertainty_bp"], 2)
    rows.append(
        _measure_row(
            name="interaction_cost",
            value_bp=interaction_value,
            uncertainty_bp=interaction_uncertainty,
            weight_bp=weights_bp["interaction_cost"],
            basis="mean_of_bounded_lesson_duration_cost_and_authored_difficulty_cost",
            provenance=list(difficulty["evidence_refs"]) + ["card.lesson.duration_minutes"],
            truth_status=RECOMMENDATION_TRUTH_STATUS,
            review_status=difficulty["review_status"],
        )
    )
    by_name = {row["name"]: row for row in rows}
    return [by_name[name] for name in FACTOR_NAMES]


def _current_hypotheses(
    hypotheses: Iterable[Mapping[str, Any]],
    learner_id: Optional[str],
    card_id: Optional[str],
    as_of: datetime,
) -> List[Dict[str, Any]]:
    bounded = []
    for hypothesis in hypotheses:
        try:
            normalized = validate_transfer_hypothesis(hypothesis)
        except ContractError as exc:
            if exc.path == "$.confidence":
                _fail(
                    "invalid_trajectory_confidence",
                    "stored trajectory confidence is outside [0,1]",
                )
            _fail(
                "invalid_trajectory_history",
                "stored transfer hypothesis does not match the strict schema",
            )
        _recorded_text, recorded_at = _timestamp(
            normalized["recorded_at"], "stored hypothesis recorded_at"
        )
        if recorded_at > as_of:
            continue
        bounded.append(normalized)
    try:
        normalized, _by_id, children = validate_transfer_hypothesis_lineage(bounded)
    except ContractError as exc:
        if exc.path == "$.confidence":
            _fail(
                "invalid_trajectory_confidence",
                "stored trajectory confidence is outside [0,1]",
            )
        _fail(
            "invalid_trajectory_history",
            "stored transfer hypothesis lineage is invalid",
        )
    heads = [
        row
        for row in normalized
        if not children[row["hypothesis_id"]]
        and row["status"] not in {"rejected", "withdrawn"}
        and (learner_id is None or row["learner_id"] == learner_id)
        and (card_id is None or row["card_id"] == card_id)
    ]
    heads.sort(key=lambda row: row["hypothesis_id"])
    return heads


def _bridge_explanations(
    profile: Mapping[str, Any], known_languages: Sequence[str], hypotheses: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    registry = {
        (row["language"], row["pattern_code"], row["relation"]): row
        for row in profile["bridge_explanations"]
    }
    known = set(known_languages)
    rows = []
    for hypothesis in hypotheses:
        for pattern in hypothesis.get("known_language_patterns", []):
            if not isinstance(pattern, Mapping) or pattern.get("language") not in known:
                continue
            key = (pattern.get("language"), pattern.get("pattern_code"), pattern.get("relation"))
            explanation = registry.get(key)
            rows.append(
                {
                    "language": pattern.get("language"),
                    "pattern_code": pattern.get("pattern_code"),
                    "relation": pattern.get("relation"),
                    "learner_position": hypothesis.get("learner_position"),
                    "confidence": hypothesis.get("confidence"),
                    "hypothesis_id": hypothesis.get("hypothesis_id"),
                    "evidence_ids": sorted(hypothesis.get("evidence_ids", [])),
                    "counterevidence_ids": sorted(
                        hypothesis.get("counterevidence_ids", [])
                    ),
                    "evidence_count": len(hypothesis.get("evidence_ids", [])),
                    "counterevidence_count": len(
                        hypothesis.get("counterevidence_ids", [])
                    ),
                    "explanation_code": (
                        explanation["explanation_code"] if explanation is not None else "coded_explanation_unavailable"
                    ),
                    "text": explanation["text"] if explanation is not None else None,
                    "truth_status": "revisable_hypothesis_not_personal_fact",
                }
            )
    rows.sort(key=lambda row: (row["language"], row["pattern_code"], row["relation"]))
    return rows


def recommend(
    *,
    request: Mapping[str, Any],
    profiles: Mapping[str, Mapping[str, Any]],
    cards: Mapping[str, Mapping[str, Any]],
    learner_profile: Mapping[str, Any],
    practices: Iterable[Mapping[str, Any]],
    lessons: Iterable[Mapping[str, Any]],
    hypotheses: Iterable[Mapping[str, Any]],
    snapshot_digest: str,
    lesson_selections: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Rank Cards with fixed obligation lanes before adjustable growth utility."""

    normalized_request = validate_request(request)
    if not isinstance(snapshot_digest, str) or not _SHA256.fullmatch(snapshot_digest):
        _fail("invalid_snapshot_digest", "snapshot_digest must be lowercase SHA-256")
    if not isinstance(learner_profile, Mapping):
        _fail("profile_contract_mismatch", "saved learner profile is invalid")
    if not isinstance(profiles, Mapping) or not isinstance(cards, Mapping):
        _fail("recommendation_content_incomplete", "recommendation content maps are invalid")
    for label, mapping in (("profile", profiles), ("Card", cards)):
        if any(
            not isinstance(code, str)
            or not re.fullmatch(r"C\d{2}", code)
            or not isinstance(row, Mapping)
            for code, row in mapping.items()
        ):
            _fail(
                "recommendation_content_incomplete",
                "recommendation %s map keys and rows are invalid" % label,
            )
    if learner_profile.get("onboarding_complete") is not True:
        _fail("profile_required", "complete onboarding before requesting recommendations")
    if learner_profile.get("learner_id") != normalized_request["learner_id"]:
        _fail("profile_mismatch", "saved profile does not match the requested learner")
    goals = learner_profile.get("goals", [])
    known_languages = learner_profile.get("known_languages", [])
    if (
        not isinstance(goals, list)
        or not goals
        or len(goals) != len(set(goals))
        or any(goal not in GOAL_NAMES for goal in goals)
    ):
        _fail("profile_contract_mismatch", "saved profile goals are invalid")
    if (
        not isinstance(known_languages, list)
        or not known_languages
        or len(known_languages) > 12
        or any(
            not isinstance(row, str)
            or not row.strip()
            or len(row) > 64
            for row in known_languages
        )
        or len({row.casefold() for row in known_languages}) != len(known_languages)
    ):
        _fail("profile_contract_mismatch", "saved known languages are invalid")
    _as_of_text, as_of = _timestamp(normalized_request["as_of"], "as_of")
    normalized_profiles = {
        code: validate_recommendation_profile(value) for code, value in profiles.items()
    }
    if set(normalized_profiles) != set(cards):
        _fail("recommendation_content_incomplete", "every Card requires exactly one recommendation profile")
    if lesson_selections is not None and (
        not isinstance(lesson_selections, Mapping)
        or any(
            not isinstance(code, str)
            or not re.fullmatch(r"C\d{2}", code)
            or not isinstance(row, Mapping)
            for code, row in lesson_selections.items()
        )
        or set(lesson_selections) - set(cards)
    ):
        _fail("invalid_lesson_selection", "lesson selections contain an unknown Card")

    practice_rows = _history_rows(
        practices, "event_id", "invalid_practice_history", "practice"
    )
    lesson_rows = _history_rows(
        lessons, "lesson_id", "invalid_lesson_history", "lesson"
    )
    hypothesis_rows = _history_rows(
        hypotheses,
        "hypothesis_id",
        "invalid_trajectory_history",
        "transfer hypothesis",
    )
    bounded_practices = _valid_practices(
        practice_rows, None, None, as_of
    )
    bounded_lessons = _card_lessons(lesson_rows, None, None, as_of)
    current_hypothesis_heads = _current_hypotheses(
        hypothesis_rows, None, None, as_of
    )
    ranked = []
    form_taxonomy = set()
    concept_taxonomy = set()
    for practice in bounded_practices:
        feedback = practice["feedback"]
        form_taxonomy.update(feedback["form_errors"])
        concept_taxonomy.update(feedback["concept_errors"])
    for lesson in bounded_lessons:
        for trace in lesson["stage_trace"]:
            form_taxonomy.update(trace["form_errors"])
            concept_taxonomy.update(trace["concept_errors"])
    if form_taxonomy & concept_taxonomy:
        _fail(
            "invalid_error_taxonomy",
            "one error code cannot change between form and concept taxonomies",
        )
    for code in sorted(cards):
        card = cards[code]
        profile = normalized_profiles[code]
        identity = card.get("identity", {})
        if profile["candidate_code"] != code or profile["card_id"] != identity.get("global_id") or profile["card_version"] != identity.get("version"):
            _fail("recommendation_content_mismatch", "recommendation profile does not bind the exact Card version")
        _validate_profile_evidence_closure(profile, card)
        card_practices = [
            practice
            for practice in bounded_practices
            if practice.get("learner_id") == normalized_request["learner_id"]
            and practice.get("card_id") == profile["card_id"]
        ]
        card_lessons = [
            lesson
            for lesson in bounded_lessons
            if lesson.get("learner_id") == normalized_request["learner_id"]
            and lesson.get("candidate_code") == code
        ]
        current_hypotheses = [
            hypothesis
            for hypothesis in current_hypothesis_heads
            if hypothesis["learner_id"] == normalized_request["learner_id"]
            and hypothesis["card_id"] == profile["card_id"]
        ]
        review_level, earliest_due, reviews = _review_lane(
            card_lessons, card_practices, profile["required_dimensions"], as_of
        )
        earliest_due_order = (
            _timestamp(earliest_due, "review_due_at")[1]
            if earliest_due is not None
            else None
        )
        misconception_level, open_errors, interference = _misconception_lane(
            profile,
            card_lessons,
            card_practices,
            current_hypotheses,
            known_languages,
        )
        evidence_level, gaps = _evidence_lane(
            card_lessons, card_practices, profile["required_dimensions"]
        )
        total = max(review_level, misconception_level, evidence_level)
        component_count = sum(
            level == total for level in (review_level, misconception_level, evidence_level)
        ) if total > 0 else 0
        factors = _dynamic_factors(
            profile,
            card,
            goals,
            card_practices,
            current_hypotheses,
            known_languages,
            misconception_level,
            normalized_request["weights_bp"],
        )
        growth_numerator = sum(
            normalized_request["weights_bp"][row["name"]] * row["_effective_bp"]
            for row in factors
        )
        growth_denominator = 10000 * sum(normalized_request["weights_bp"].values())
        for row in factors:
            row.pop("_effective_bp", None)
        if review_level == total and total > 0:
            action = "review_due"
        elif misconception_level == total and total > 0:
            action = "resolve_coded_error"
        elif evidence_level == total and total > 0:
            action = "close_evidence_gap"
        else:
            action = "begin_growth_mission"
        open_occurrences = sum(row["occurrences"] for row in open_errors)
        title = next(
            (
                label.get("text")
                for label in card.get("labels", [])
                if isinstance(label, Mapping) and isinstance(label.get("text"), str)
            ),
            code,
        )
        selection = _lesson_selection(
            (lesson_selections or {}).get(code), profile["card_version"]
        )
        row = {
            "candidate_code": code,
            "card_id": profile["card_id"],
            "card_version": profile["card_version"],
            "title": title,
            "languages": list(card.get("languages", [])),
            "intended_outcome": card.get("intended_outcome"),
            "duration_minutes": card.get("lesson", {}).get("duration_minutes"),
            "action": action,
            "obligations": {
                "review": review_level,
                "misconception": misconception_level,
                "evidence_gap": evidence_level,
                "total": total,
                "component_count_at_total": component_count,
                "ordering_lock": "obligation_lane_precedes_adjustable_growth_utility",
                "earliest_unsatisfied_due_at": earliest_due,
                "unsatisfied_reviews": reviews,
                "open_errors": open_errors,
                "open_error_occurrences": open_occurrences,
                "required_dimension_gaps": gaps,
                "possible_interference_current": interference,
            },
            "growth": {
                "numerator": growth_numerator,
                "denominator": growth_denominator,
                "utility": _display_ratio(growth_numerator, growth_denominator),
                "rank_arithmetic": "integer_basis_points",
            },
            "factors": factors,
            "known_language_bridges": _bridge_explanations(
                profile, known_languages, current_hypotheses
            ),
            "lesson_selection": selection,
            "truth_status": RECOMMENDATION_TRUTH_STATUS,
            "_sort": (
                -total,
                -component_count if total > 0 else 0,
                -(review_level + misconception_level + evidence_level),
                1 if earliest_due is None else 0,
                earliest_due_order or datetime.max.replace(tzinfo=timezone.utc),
                -min(open_occurrences, 2),
                -len(gaps),
                -growth_numerator,
                code,
            ),
        }
        ranked.append(row)
    ranked.sort(key=lambda row: row["_sort"])
    for index, row in enumerate(ranked, start=1):
        row.pop("_sort", None)
        row["rank"] = index
    selected = ranked[: normalized_request["limit"]]
    result = {
        "ok": True,
        "schema_version": RECOMMENDATION_PROJECTION_SCHEMA,
        "dry_run": True,
        "status": "computed_not_stored",
        "as_of": normalized_request["as_of"],
        "policy": policy(),
        "weights": normalized_request["weights"],
        "snapshot_digest": snapshot_digest,
        "recommendations": selected,
        "recommendation_count": len(selected),
        "candidate_count": len(ranked),
        "blocked": [],
        "live_history_unchanged": True,
        "persistence": "none_preview_only",
    }
    result["projection_digest"] = digest(result)
    return result
