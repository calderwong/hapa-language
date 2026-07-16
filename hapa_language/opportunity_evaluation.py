"""Deterministic benchmark, calibration, value, ranking, and triage contracts.

Scientific confidence and pedagogical value are deliberately separate.  This
module never creates a teaching Card or accepts an expression claim.  It turns
already provenance-bound opportunity evidence into inspectable engineering
receipts and review queues while preserving pair-specific calibration debt.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .opportunity_taxonomy import (
    DIRECTED_LANGUAGE_PAIRS,
    REVIEW_STATES,
    SUPPORTED_LANGUAGES,
    TARGET_REALIZATIONS,
    TRUTH_STATES,
)


BENCHMARK_SCHEMA = "hapa.language.gap-benchmark-report.v1"
BENCHMARK_PROTOCOL_SCHEMA = "hapa.language.gap-benchmark-protocol.v1"
CALIBRATION_SCHEMA = "hapa.language.gap-confidence-calibration.v1"
HELD_OUT_CALIBRATION_SCHEMA = "hapa.language.held-out-confidence-evaluation.v1"
VALUE_POLICY_SCHEMA = "hapa.language.opportunity-value-policy.v1"
VALUE_SCORE_SCHEMA = "hapa.language.opportunity-value-score.v1"
RANKING_SCHEMA = "hapa.language.opportunity-ranking.v1"
TRIAGE_SCHEMA = "hapa.language.opportunity-triage-projection.v1"

MIN_BENCHMARK_ITEMS_PER_PAIR = 20
MIN_CALIBRATION_ITEMS_PER_PAIR = 50
CALIBRATION_BIN_COUNT = 10

POSITIVE_COMPONENT_WEIGHTS: Mapping[str, int] = {
    "functional_leverage": 1200,
    "compositional_leverage": 700,
    "conceptual_divergence": 600,
    "information_loss": 700,
    "learner_confusion": 700,
    "cultural_explanatory_value": 500,
    "emotional_value": 400,
    "cross_pair_reuse": 600,
    "usage_dispersion": 800,
    "domain_breadth": 500,
    "evidence_quality": 1200,
    "novelty": 400,
    "learner_relevance": 800,
    "card_readiness": 500,
    "register_currency": 400,
}
PENALTY_COMPONENT_WEIGHTS: Mapping[str, int] = {
    "uncertainty": 6000,
    "review_cost": 4000,
}
PENALTY_SHARE_BASIS_POINTS = 3000

TRIAGE_STATUSES = (
    "data_repair",
    "evidence_pending",
    "benchmark_pending",
    "calibration_pending",
    "bilingual_review_required",
    "adjudication_required",
    "card_candidate_ready",
    "deferred",
    "rejected",
    "superseded",
)

BENCHMARK_CONTROL_CLASSES = (
    "exact_translation",
    "lexicalized_mwe",
    "productive_grammar",
    "named_entity",
    "resource_gap",
    "known_uncertainty",
)

BENCHMARK_SAMPLE_STATUSES = (
    "human_adjudicated_gold",
    "human_review_pending",
    "synthetic_fixture",
)


class OpportunityEvaluationError(ValueError):
    """Stable validation failure for opportunity-evaluation inputs."""

    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__("%s at %s: %s" % (code, path, message))
        self.code = code
        self.path = path


def _fail(code: str, path: str, message: str) -> None:
    raise OpportunityEvaluationError(code, path, message)


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("type", path, "must be an object")
    return value


def _closed(value: Mapping[str, Any], fields: Iterable[str], path: str) -> None:
    expected = set(fields)
    missing = sorted(expected - set(value))
    extra = sorted(set(value) - expected)
    if missing:
        _fail("required", path, "missing %s" % ", ".join(missing))
    if extra:
        _fail("unknown_field", path, "unknown %s" % ", ".join(extra))


def _text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _fail("string", path, "must be non-empty text without NUL")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError as exc:
        raise OpportunityEvaluationError("utf8", path, "must be valid UTF-8") from exc
    return value


def _language(value: Any, path: str) -> str:
    selected = _text(value, path)
    if selected not in SUPPORTED_LANGUAGES:
        _fail("language", path, "is outside the six-language closure")
    return selected


def _pair(source: Any, target: Any, path: str) -> Tuple[str, str]:
    pair = (_language(source, path + ".source_language"), _language(target, path + ".target_language"))
    if pair not in DIRECTED_LANGUAGE_PAIRS:
        _fail("directed_pair", path, "requires two different supported languages")
    return pair


def _integer(value: Any, path: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        _fail("range", path, "must be an integer from %d through %d" % (minimum, maximum))
    return value


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail("boolean", path, "must be boolean")
    return value


def _strings(value: Any, path: str, *, allow_empty: bool = True) -> List[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        _fail("array", path, "must be an array")
    result = [_text(item, "%s[%d]" % (path, index)) for index, item in enumerate(value)]
    if len(result) != len(set(result)):
        _fail("unique", path, "must not contain duplicates")
    return result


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
        raise OpportunityEvaluationError("canonical_json", "$", "must contain finite JSON") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def value_policy() -> Dict[str, Any]:
    """Return the frozen, integer-only opportunity-value policy."""

    policy = {
        "schema_version": VALUE_POLICY_SCHEMA,
        "policy_version": "hapa.language.opportunity-value.v1",
        "positive_component_weights": dict(sorted(POSITIVE_COMPONENT_WEIGHTS.items())),
        "penalty_component_weights": dict(sorted(PENALTY_COMPONENT_WEIGHTS.items())),
        "penalty_share_basis_points": PENALTY_SHARE_BASIS_POINTS,
        "component_range_basis_points": [0, 10000],
        "missing_component_evidence": "reject_nonzero_component",
        "excluded_inputs": [
            "hidden_llm_score",
            "hidden_popularity_score",
            "scientific_confidence_as_learning_value",
        ],
        "scientific_confidence_is_value_component": False,
        "pair_and_domain_normalization": "stable_within_group_percentile_then_60_20_20_blend",
        "tie_break": "opportunity_id_utf8_ascending",
        "diversity": {
            "pair_share_ceiling_basis_points": 2000,
            "source_language_share_ceiling_basis_points": 3400,
            "target_language_share_ceiling_basis_points": 3400,
            "domain_share_ceiling_basis_points": 3400,
            "relaxation": "explicit_only_after_no_candidate_can_satisfy_current_caps",
        },
        "claim_boundary": {
            "teaching_acceptance": False,
            "automatic_publication": False,
            "automatic_card_creation": False,
            "uncalibrated_pairs_require_review": True,
        },
    }
    policy["policy_sha256"] = _digest(policy)
    return policy


def _weighted_mean(values: Mapping[str, int], weights: Mapping[str, int]) -> int:
    numerator = sum(values[name] * weight for name, weight in weights.items())
    denominator = sum(weights.values())
    return (numerator + denominator // 2) // denominator


def score_opportunity(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Score pedagogical value without converting confidence into value."""

    item = _mapping(value, "$")
    fields = {
        "opportunity_id",
        "source_language",
        "target_language",
        "domain",
        "truth_status",
        "review_status",
        "calibration_status",
        "scientific_confidence_basis_points",
        "components",
        "evidence_obligations",
        "blocking_counterevidence",
        "component_evidence_ids",
        "hard_gates",
    }
    _closed(item, fields, "$")
    opportunity_id = _text(item["opportunity_id"], "$.opportunity_id")
    source, target = _pair(item["source_language"], item["target_language"], "$")
    domain = _text(item["domain"], "$.domain")
    truth_status = _text(item["truth_status"], "$.truth_status")
    if truth_status not in TRUTH_STATES:
        _fail("truth_status", "$.truth_status", "has an unsupported truth state")
    review_status = _text(item["review_status"], "$.review_status")
    if review_status not in REVIEW_STATES:
        _fail("review_status", "$.review_status", "has an unsupported review state")
    calibration_status = _text(item["calibration_status"], "$.calibration_status")
    if calibration_status not in {"pair_calibrated", "pair_uncalibrated"}:
        _fail("calibration_status", "$.calibration_status", "has an unsupported value")
    confidence = _integer(
        item["scientific_confidence_basis_points"],
        "$.scientific_confidence_basis_points",
        0,
        10000,
    )
    obligations = sorted(_strings(item["evidence_obligations"], "$.evidence_obligations"))
    blocking = _boolean(item["blocking_counterevidence"], "$.blocking_counterevidence")
    components = _mapping(item["components"], "$.components")
    expected_components = set(POSITIVE_COMPONENT_WEIGHTS) | set(PENALTY_COMPONENT_WEIGHTS)
    _closed(components, expected_components, "$.components")
    normalized_components = {
        name: _integer(components[name], "$.components.%s" % name, 0, 10000)
        for name in sorted(expected_components)
    }
    component_evidence = _mapping(item["component_evidence_ids"], "$.component_evidence_ids")
    _closed(component_evidence, expected_components, "$.component_evidence_ids")
    normalized_component_evidence = {
        name: sorted(
            _strings(
                component_evidence[name],
                "$.component_evidence_ids.%s" % name,
            )
        )
        for name in sorted(expected_components)
    }
    for name, component_value in normalized_components.items():
        if component_value and not normalized_component_evidence[name]:
            _fail(
                "component_evidence",
                "$.component_evidence_ids.%s" % name,
                "must bind every nonzero component to inspectable evidence",
            )
    hard_gates = _mapping(item["hard_gates"], "$.hard_gates")
    _closed(
        hard_gates,
        {
            "provenance_verified",
            "rights_cleared",
            "integrity_verified",
            "resource_complete",
            "duplicate_of",
            "superseded_by",
        },
        "$.hard_gates",
    )
    normalized_gates: Dict[str, Any] = {
        name: _boolean(hard_gates[name], "$.hard_gates.%s" % name)
        for name in (
            "provenance_verified",
            "rights_cleared",
            "integrity_verified",
            "resource_complete",
        )
    }
    for name in ("duplicate_of", "superseded_by"):
        raw = hard_gates[name]
        normalized_gates[name] = None if raw is None else _text(raw, "$.hard_gates.%s" % name)
    positive = _weighted_mean(normalized_components, POSITIVE_COMPONENT_WEIGHTS)
    penalty = _weighted_mean(normalized_components, PENALTY_COMPONENT_WEIGHTS)
    penalty_applied = (penalty * PENALTY_SHARE_BASIS_POINTS + 5000) // 10000
    total = max(0, min(10000, positive - penalty_applied))
    exclusion_reasons: List[str] = []
    if truth_status == "resource_gap" or not normalized_gates["resource_complete"]:
        exclusion_reasons.append("resource_gap_or_incomplete")
    if not normalized_gates["provenance_verified"]:
        exclusion_reasons.append("provenance_unverified")
    if not normalized_gates["rights_cleared"]:
        exclusion_reasons.append("rights_not_cleared")
    if not normalized_gates["integrity_verified"]:
        exclusion_reasons.append("integrity_unverified")
    if normalized_gates["duplicate_of"] is not None:
        exclusion_reasons.append("duplicate_candidate")
    if normalized_gates["superseded_by"] is not None:
        exclusion_reasons.append("superseded_candidate")
    if blocking:
        exclusion_reasons.append("blocking_counterevidence")
    exclusion_reasons.sort()
    rank_eligible = not exclusion_reasons
    route = (
        "data_repair"
        if "resource_gap_or_incomplete" in exclusion_reasons
        else ("opportunity_review" if rank_eligible else "hard_gate_review")
    )
    policy = value_policy()
    result = {
        "schema_version": VALUE_SCORE_SCHEMA,
        "policy_version": policy["policy_version"],
        "policy_sha256": policy["policy_sha256"],
        "opportunity_id": opportunity_id,
        "source_language": source,
        "target_language": target,
        "domain": domain,
        "truth_status": truth_status,
        "review_status": review_status,
        "calibration_status": calibration_status,
        "scientific_confidence_basis_points": confidence,
        "scientific_confidence_is_value_component": False,
        "positive_basis_points": positive,
        "penalty_basis_points": penalty,
        "penalty_applied_basis_points": penalty_applied,
        "total_basis_points": total if rank_eligible else 0,
        "uncertainty_basis_points": normalized_components["uncertainty"],
        "components": normalized_components,
        "component_evidence_ids": normalized_component_evidence,
        "evidence_obligations": obligations,
        "blocking_counterevidence": blocking,
        "hard_gates": normalized_gates,
        "exclusion_reason_codes": exclusion_reasons,
        "rank_eligible": rank_eligible,
        "route": route,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "automatic_publication": False,
        "automatic_card_creation": False,
    }
    result["score_sha256"] = _digest(result)
    return result


def validate_value_score(value: Mapping[str, Any], path: str = "$") -> Dict[str, Any]:
    """Recompute a complete score receipt instead of trusting its outer hash."""

    item = dict(_mapping(value, path))
    fields = {
        "schema_version",
        "policy_version",
        "policy_sha256",
        "opportunity_id",
        "source_language",
        "target_language",
        "domain",
        "truth_status",
        "review_status",
        "calibration_status",
        "scientific_confidence_basis_points",
        "scientific_confidence_is_value_component",
        "positive_basis_points",
        "penalty_basis_points",
        "penalty_applied_basis_points",
        "total_basis_points",
        "uncertainty_basis_points",
        "components",
        "component_evidence_ids",
        "evidence_obligations",
        "blocking_counterevidence",
        "hard_gates",
        "exclusion_reason_codes",
        "rank_eligible",
        "route",
        "candidate_only",
        "accepted_for_teaching",
        "automatic_publication",
        "automatic_card_creation",
        "score_sha256",
    }
    _closed(item, fields, path)
    recomputed = score_opportunity(
        {
            "opportunity_id": item["opportunity_id"],
            "source_language": item["source_language"],
            "target_language": item["target_language"],
            "domain": item["domain"],
            "truth_status": item["truth_status"],
            "review_status": item["review_status"],
            "calibration_status": item["calibration_status"],
            "scientific_confidence_basis_points": item[
                "scientific_confidence_basis_points"
            ],
            "components": item["components"],
            "component_evidence_ids": item["component_evidence_ids"],
            "evidence_obligations": item["evidence_obligations"],
            "blocking_counterevidence": item["blocking_counterevidence"],
            "hard_gates": item["hard_gates"],
        }
    )
    if item != recomputed:
        _fail("score_rederivation", path, "does not equal the deterministic policy result")
    return recomputed


def _percentiles(rows: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> Dict[str, int]:
    groups: Dict[Tuple[str, ...], List[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[tuple(str(row[key]) for key in keys)].append(row)
    result: Dict[str, int] = {}
    for group in groups.values():
        ordered = sorted(
            group,
            key=lambda row: (
                -int(row["total_basis_points"]),
                int(row["uncertainty_basis_points"]),
                str(row["opportunity_id"]),
            ),
        )
        if len(ordered) == 1:
            result[str(ordered[0]["opportunity_id"])] = 10000
            continue
        denominator = len(ordered) - 1
        for index, row in enumerate(ordered):
            result[str(row["opportunity_id"])] = (
                (denominator - index) * 10000 + denominator // 2
            ) // denominator
    return result


def _ceiling(limit: int, basis_points: int) -> int:
    return max(1, (limit * basis_points + 9999) // 10000)


def _pareto_frontier(rows: Sequence[Mapping[str, Any]]) -> Dict[str, bool]:
    """Return exact vector dominance without collapsing factors to one score."""

    result: Dict[str, bool] = {}
    for row in rows:
        components = row["components"]
        dominated = False
        for other in rows:
            if other["opportunity_id"] == row["opportunity_id"]:
                continue
            other_components = other["components"]
            no_worse = all(
                int(other_components[name]) >= int(components[name])
                for name in POSITIVE_COMPONENT_WEIGHTS
            ) and all(
                int(other_components[name]) <= int(components[name])
                for name in PENALTY_COMPONENT_WEIGHTS
            )
            strictly_better = any(
                int(other_components[name]) > int(components[name])
                for name in POSITIVE_COMPONENT_WEIGHTS
            ) or any(
                int(other_components[name]) < int(components[name])
                for name in PENALTY_COMPONENT_WEIGHTS
            )
            if no_worse and strictly_better:
                dominated = True
                break
        result[str(row["opportunity_id"])] = not dominated
    return result


def rank_opportunities(scores: Sequence[Mapping[str, Any]], *, limit: int = 100) -> Dict[str, Any]:
    """Create a stable normalized queue with explicit diversity-cap relaxation."""

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        _fail("limit", "$.limit", "must be from 1 through 1000")
    normalized: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    seen = set()
    for index, raw in enumerate(scores):
        row = validate_value_score(raw, "$[%d]" % index)
        opportunity_id = _text(row["opportunity_id"], "$[%d].opportunity_id" % index)
        if opportunity_id in seen:
            _fail("unique", "$", "contains duplicate opportunity_id")
        seen.add(opportunity_id)
        if row["rank_eligible"]:
            normalized.append(row)
        else:
            excluded.append(row)
    pair_percentile = _percentiles(normalized, ("source_language", "target_language"))
    domain_percentile = _percentiles(normalized, ("domain",))
    candidates: List[Dict[str, Any]] = []
    pareto = _pareto_frontier(normalized)
    for row in normalized:
        opportunity_id = str(row["opportunity_id"])
        blended = (
            int(row["total_basis_points"]) * 6000
            + pair_percentile[opportunity_id] * 2000
            + domain_percentile[opportunity_id] * 2000
            + 5000
        ) // 10000
        selected = dict(row)
        selected["pair_percentile_basis_points"] = pair_percentile[opportunity_id]
        selected["domain_percentile_basis_points"] = domain_percentile[opportunity_id]
        selected["normalized_basis_points"] = blended
        selected["pareto_frontier"] = pareto[opportunity_id]
        candidates.append(selected)
    candidates.sort(
        key=lambda row: (
            -int(row["normalized_basis_points"]),
            -int(row["total_basis_points"]),
            int(row["uncertainty_basis_points"]),
            str(row["opportunity_id"]),
        )
    )
    maximum = min(limit, len(candidates))
    caps = {
        "pair": _ceiling(maximum or 1, 2000),
        "source_language": _ceiling(maximum or 1, 3400),
        "target_language": _ceiling(maximum or 1, 3400),
        "domain": _ceiling(maximum or 1, 3400),
    }
    counts: Dict[str, Dict[Any, int]] = {
        "pair": defaultdict(int),
        "source_language": defaultdict(int),
        "target_language": defaultdict(int),
        "domain": defaultdict(int),
    }
    selected_rows: List[Dict[str, Any]] = []
    remaining = list(candidates)
    relaxation = 0
    while remaining and len(selected_rows) < maximum:
        chosen_index: Optional[int] = None
        for index, row in enumerate(remaining):
            pair_key = (row["source_language"], row["target_language"])
            if relaxation < 1 and counts["pair"][pair_key] >= caps["pair"]:
                continue
            if relaxation < 2 and counts["source_language"][row["source_language"]] >= caps["source_language"]:
                continue
            if relaxation < 3 and counts["target_language"][row["target_language"]] >= caps["target_language"]:
                continue
            if relaxation < 4 and counts["domain"][row["domain"]] >= caps["domain"]:
                continue
            chosen_index = index
            break
        if chosen_index is None:
            relaxation += 1
            if relaxation > 4:
                chosen_index = 0
            else:
                continue
        row = remaining.pop(chosen_index)
        pair_key = (row["source_language"], row["target_language"])
        counts["pair"][pair_key] += 1
        counts["source_language"][row["source_language"]] += 1
        counts["target_language"][row["target_language"]] += 1
        counts["domain"][row["domain"]] += 1
        projected = dict(row)
        projected["rank_position"] = len(selected_rows) + 1
        projected["quota_relaxation_level"] = relaxation
        selected_rows.append(projected)
    for index, row in enumerate(selected_rows):
        previous = None if index == 0 else selected_rows[index - 1]
        next_row = None if index + 1 == len(selected_rows) else selected_rows[index + 1]
        row["comparison_to_previous"] = (
            None
            if previous is None
            else {
                "previous_opportunity_id": previous["opportunity_id"],
                "normalized_delta_basis_points": int(previous["normalized_basis_points"])
                - int(row["normalized_basis_points"]),
                "raw_value_delta_basis_points": int(previous["total_basis_points"])
                - int(row["total_basis_points"]),
                "component_deltas": {
                    name: int(previous["components"][name]) - int(row["components"][name])
                    for name in sorted(set(POSITIVE_COMPONENT_WEIGHTS) | set(PENALTY_COMPONENT_WEIGHTS))
                },
            }
        )
        row["sensitivity_margin_to_next_basis_points"] = (
            None
            if next_row is None
            else int(row["normalized_basis_points"])
            - int(next_row["normalized_basis_points"])
        )
    excluded_rows = [
        {
            "score": row,
            "opportunity_id": row["opportunity_id"],
            "reason_codes": list(row["exclusion_reason_codes"]),
            "route": row["route"],
            "duplicate_of": row["hard_gates"]["duplicate_of"],
            "superseded_by": row["hard_gates"]["superseded_by"],
        }
        for row in sorted(excluded, key=lambda value: str(value["opportunity_id"]))
    ]
    source_scores = sorted(
        normalized + excluded, key=lambda value: str(value["opportunity_id"])
    )
    result = {
        "schema_version": RANKING_SCHEMA,
        "policy_sha256": value_policy()["policy_sha256"],
        "input_count": len(scores),
        "eligible_count": len(candidates),
        "excluded_count": len(excluded_rows),
        "selected_count": len(selected_rows),
        "limit": limit,
        "caps": caps,
        "maximum_relaxation_level": max(
            (int(row["quota_relaxation_level"]) for row in selected_rows),
            default=0,
        ),
        "normalization": "raw_60_pair_percentile_20_domain_percentile_20",
        "tie_break": "normalized_desc_raw_desc_uncertainty_asc_opportunity_id_asc",
        "rows": selected_rows,
        "excluded_rows": excluded_rows,
        "source_scores": source_scores,
        "hard_gate_order": "provenance_rights_integrity_resource_dedupe_counterevidence_before_ranking",
        "pareto_review_required": True,
        "candidate_only": True,
        "accepted_for_teaching": False,
    }
    result["projection_sha256"] = _digest(result)
    return result


def validate_ranking_receipt(value: Mapping[str, Any], path: str = "$") -> Dict[str, Any]:
    """Rebuild a ranking from its bound score receipts; a new hash is insufficient."""

    item = dict(_mapping(value, path))
    supplied = item.get("projection_sha256")
    basis = dict(item)
    basis.pop("projection_sha256", None)
    if item.get("schema_version") != RANKING_SCHEMA or supplied != _digest(basis):
        _fail("ranking_receipt", path, "does not verify")
    source = item.get("source_scores")
    if not isinstance(source, list):
        _fail("ranking_source", path + ".source_scores", "must be an array")
    scores = [validate_value_score(row, "%s.source_scores[%d]" % (path, index)) for index, row in enumerate(source)]
    rebuilt = rank_opportunities(scores, limit=item.get("limit"))
    if rebuilt != item:
        _fail("ranking_rederivation", path, "does not equal the deterministic ranking result")
    return rebuilt


def _f1_basis_points(confusion: Mapping[str, Mapping[str, int]], label: str) -> int:
    true_positive = int(confusion.get(label, {}).get(label, 0))
    false_positive = sum(
        int(row.get(label, 0)) for actual, row in confusion.items() if actual != label
    )
    false_negative = sum(
        int(value) for predicted, value in confusion.get(label, {}).items() if predicted != label
    )
    denominator = 2 * true_positive + false_positive + false_negative
    return 0 if denominator == 0 else (2 * true_positive * 10000 + denominator // 2) // denominator


def benchmark_classifier(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Evaluate blinded, independently reviewed classifier examples."""

    confusion: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    pair_counts: Dict[str, int] = defaultdict(int)
    rejected: Dict[str, int] = defaultdict(int)
    accepted = 0
    correct = 0
    seen = set()
    for index, raw in enumerate(rows):
        item = _mapping(raw, "$[%d]" % index)
        fields = {
            "item_id",
            "source_language",
            "target_language",
            "predicted_realization",
            "adjudicated_realization",
            "reviewer_ids",
            "blinded",
            "evidence_ids",
        }
        _closed(item, fields, "$[%d]" % index)
        item_id = _text(item["item_id"], "$[%d].item_id" % index)
        if item_id in seen:
            _fail("unique", "$", "contains duplicate benchmark item_id")
        seen.add(item_id)
        source, target = _pair(item["source_language"], item["target_language"], "$[%d]" % index)
        predicted = _text(item["predicted_realization"], "$[%d].predicted_realization" % index)
        actual = _text(item["adjudicated_realization"], "$[%d].adjudicated_realization" % index)
        if predicted not in TARGET_REALIZATIONS or actual not in TARGET_REALIZATIONS:
            _fail("realization", "$[%d]" % index, "contains an unsupported realization")
        reviewers = _strings(item["reviewer_ids"], "$[%d].reviewer_ids" % index, allow_empty=False)
        blinded = _boolean(item["blinded"], "$[%d].blinded" % index)
        evidence = _strings(item["evidence_ids"], "$[%d].evidence_ids" % index, allow_empty=False)
        if len(reviewers) < 2:
            rejected["fewer_than_two_independent_reviewers"] += 1
            continue
        if not blinded:
            rejected["not_blinded"] += 1
            continue
        if not evidence:
            rejected["missing_evidence"] += 1
            continue
        pair_key = "%s>%s" % (source, target)
        pair_counts[pair_key] += 1
        confusion[actual][predicted] += 1
        accepted += 1
        correct += int(predicted == actual)
    labels = sorted(set(confusion) | {label for row in confusion.values() for label in row})
    normalized_confusion = {
        actual: {predicted: int(confusion[actual].get(predicted, 0)) for predicted in labels}
        for actual in labels
    }
    per_label_f1 = {
        label: _f1_basis_points(normalized_confusion, label) for label in labels
    }
    macro_f1 = (
        0
        if not per_label_f1
        else (sum(per_label_f1.values()) + len(per_label_f1) // 2) // len(per_label_f1)
    )
    result = {
        "schema_version": BENCHMARK_SCHEMA,
        "input_count": len(rows),
        "accepted_count": accepted,
        "rejected": dict(sorted(rejected.items())),
        "accuracy_basis_points": 0 if accepted == 0 else (correct * 10000 + accepted // 2) // accepted,
        "macro_f1_basis_points": macro_f1,
        "per_label_f1_basis_points": per_label_f1,
        "confusion": normalized_confusion,
        "pair_counts": dict(sorted(pair_counts.items())),
        "pair_status": {
            "%s>%s" % pair: (
                "benchmark_sufficient"
                if pair_counts.get("%s>%s" % pair, 0) >= MIN_BENCHMARK_ITEMS_PER_PAIR
                else "benchmark_insufficient"
            )
            for pair in DIRECTED_LANGUAGE_PAIRS
        },
        "minimum_items_per_pair": MIN_BENCHMARK_ITEMS_PER_PAIR,
        "claim_boundary": "engineering_classifier_benchmark_not_linguistic_truth_or_teaching_acceptance",
    }
    result["report_sha256"] = _digest(result)
    return result


def benchmark_protocol(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Validate blinded bilingual packets without calling fixtures human gold."""

    gold_rows: List[Dict[str, Any]] = []
    sample_status_counts: Dict[str, int] = defaultdict(int)
    domain_counts: Dict[str, int] = defaultdict(int)
    control_counts: Dict[str, int] = defaultdict(int)
    sample_manifest: List[Dict[str, Any]] = []
    seen = set()
    for index, raw in enumerate(rows):
        path = "$[%d]" % index
        item = _mapping(raw, path)
        fields = {
            "item_id",
            "source_language",
            "target_language",
            "domain",
            "control_class",
            "sample_status",
            "predicted_realization",
            "reviewer_judgments",
            "adjudicated_realization",
            "adjudicator_id",
            "blinded",
            "system_scores_visible",
            "sense_definition",
            "source_context",
            "target_context",
            "evidence_ids",
        }
        _closed(item, fields, path)
        item_id = _text(item["item_id"], path + ".item_id")
        if item_id in seen:
            _fail("unique", "$", "contains duplicate benchmark item_id")
        seen.add(item_id)
        source, target = _pair(item["source_language"], item["target_language"], path)
        domain = _text(item["domain"], path + ".domain")
        control = _text(item["control_class"], path + ".control_class")
        if control not in BENCHMARK_CONTROL_CLASSES:
            _fail("control_class", path + ".control_class", "has an unsupported control")
        status = _text(item["sample_status"], path + ".sample_status")
        if status not in BENCHMARK_SAMPLE_STATUSES:
            _fail("sample_status", path + ".sample_status", "has an unsupported status")
        predicted = _text(item["predicted_realization"], path + ".predicted_realization")
        if predicted not in TARGET_REALIZATIONS:
            _fail("realization", path + ".predicted_realization", "is unsupported")
        if not _boolean(item["blinded"], path + ".blinded"):
            _fail("blinding", path + ".blinded", "review packet must be blinded")
        if _boolean(item["system_scores_visible"], path + ".system_scores_visible"):
            _fail("blinding", path + ".system_scores_visible", "system scores must be hidden")
        _text(item["sense_definition"], path + ".sense_definition")
        _text(item["source_context"], path + ".source_context")
        _text(item["target_context"], path + ".target_context")
        evidence_ids = _strings(item["evidence_ids"], path + ".evidence_ids", allow_empty=False)
        judgments_raw = item["reviewer_judgments"]
        if not isinstance(judgments_raw, list):
            _fail("array", path + ".reviewer_judgments", "must be an array")
        judgments: List[Dict[str, str]] = []
        for judgment_index, raw_judgment in enumerate(judgments_raw):
            judgment_path = "%s.reviewer_judgments[%d]" % (path, judgment_index)
            judgment = _mapping(raw_judgment, judgment_path)
            _closed(judgment, {"reviewer_id", "realization"}, judgment_path)
            label = _text(judgment["realization"], judgment_path + ".realization")
            if label not in TARGET_REALIZATIONS:
                _fail("realization", judgment_path + ".realization", "is unsupported")
            judgments.append(
                {
                    "reviewer_id": _text(judgment["reviewer_id"], judgment_path + ".reviewer_id"),
                    "realization": label,
                }
            )
        reviewer_ids = [item["reviewer_id"] for item in judgments]
        if len(reviewer_ids) != len(set(reviewer_ids)):
            _fail("reviewer_independence", path + ".reviewer_judgments", "reviewers must be distinct")
        adjudicated = item["adjudicated_realization"]
        adjudicator = item["adjudicator_id"]
        sample_status_counts[status] += 1
        domain_counts[domain] += 1
        control_counts[control] += 1
        sample_manifest.append(
            {
                "item_id": item_id,
                "source_language": source,
                "target_language": target,
                "domain": domain,
                "control_class": control,
                "sample_status": status,
                "reviewer_ids": sorted(reviewer_ids),
                "evidence_ids": sorted(evidence_ids),
            }
        )
        if status != "human_adjudicated_gold":
            # Fixtures and pending packets remain visible to coverage planning,
            # but never enter classifier truth metrics.
            continue
        if len(reviewer_ids) < 2:
            _fail("reviewer_independence", path, "gold requires two bilingual judgments")
        if not isinstance(adjudicated, str) or adjudicated not in TARGET_REALIZATIONS:
            _fail("adjudication", path + ".adjudicated_realization", "gold requires an adjudicated label")
        adjudicator_id = _text(adjudicator, path + ".adjudicator_id")
        if adjudicator_id in reviewer_ids:
            _fail("adjudicator_independence", path + ".adjudicator_id", "must be independent of both judgments")
        gold_rows.append(
            {
                "item_id": item_id,
                "source_language": source,
                "target_language": target,
                "predicted_realization": predicted,
                "adjudicated_realization": adjudicated,
                "reviewer_ids": reviewer_ids,
                "blinded": True,
                "evidence_ids": sorted(evidence_ids),
            }
        )
    classifier = benchmark_classifier(gold_rows)
    all_pairs_sampled = all(
        classifier["pair_counts"].get("%s>%s" % pair, 0) > 0
        for pair in DIRECTED_LANGUAGE_PAIRS
    )
    all_controls_sampled = all(control_counts.get(value, 0) > 0 for value in BENCHMARK_CONTROL_CLASSES)
    sufficient_pairs = all(
        value == "benchmark_sufficient" for value in classifier["pair_status"].values()
    )
    result = {
        "schema_version": BENCHMARK_PROTOCOL_SCHEMA,
        "input_count": len(rows),
        "gold_count": len(gold_rows),
        "sample_status_counts": dict(sorted(sample_status_counts.items())),
        "domain_counts": dict(sorted(domain_counts.items())),
        "control_counts": dict(sorted(control_counts.items())),
        "sample_manifest": sorted(sample_manifest, key=lambda value: value["item_id"]),
        "sample_manifest_sha256": _digest(
            sorted(sample_manifest, key=lambda value: value["item_id"])
        ),
        "all_directed_pairs_sampled": all_pairs_sampled,
        "all_required_controls_sampled": all_controls_sampled,
        "all_pairs_benchmark_sufficient": sufficient_pairs,
        "status": (
            "protocol_complete"
            if all_pairs_sampled and all_controls_sampled and sufficient_pairs
            else "human_evidence_incomplete"
        ),
        "classifier_report": classifier,
        "gold_rule": "two_distinct_bilingual_judgments_plus_independent_adjudication",
        "fixture_rule": "synthetic_and_pending_packets_never_enter_gold_metrics",
        "scores_hidden_from_reviewers": True,
        "missing_reviewers_disable_calibration": True,
        "automatic_promotion_allowed": False,
    }
    result["report_sha256"] = _digest(result)
    return result


def _pool_monotonic(bins: List[Dict[str, int]]) -> List[Dict[str, int]]:
    pools: List[Dict[str, int]] = []
    for item in bins:
        pools.append(dict(item))
        while len(pools) >= 2:
            left = pools[-2]
            right = pools[-1]
            # Exact rational comparison: calibration never depends on a
            # platform float or locale-specific formatting.
            if (left["successes"] + 1) * (right["count"] + 2) <= (
                right["successes"] + 1
            ) * (left["count"] + 2):
                break
            merged = {
                "first_bin": left["first_bin"],
                "last_bin": right["last_bin"],
                "count": left["count"] + right["count"],
                "successes": left["successes"] + right["successes"],
            }
            pools[-2:] = [merged]
    result: List[Dict[str, int]] = []
    for pool in pools:
        calibrated = ((pool["successes"] + 1) * 10000 + (pool["count"] + 2) // 2) // (pool["count"] + 2)
        for bin_index in range(pool["first_bin"], pool["last_bin"] + 1):
            result.append(
                {
                    "bin": bin_index,
                    "pool_first_bin": pool["first_bin"],
                    "pool_last_bin": pool["last_bin"],
                    "calibrated_basis_points": calibrated,
                }
            )
    return result


def calibrate_confidence(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Fit separate monotonic empirical calibrators for each directed pair."""

    by_pair: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    seen = set()
    for index, raw in enumerate(rows):
        item = _mapping(raw, "$[%d]" % index)
        fields = {
            "item_id",
            "source_language",
            "target_language",
            "raw_confidence_basis_points",
            "correct",
            "reviewer_ids",
            "blinded",
        }
        _closed(item, fields, "$[%d]" % index)
        item_id = _text(item["item_id"], "$[%d].item_id" % index)
        if item_id in seen:
            _fail("unique", "$", "contains duplicate calibration item_id")
        seen.add(item_id)
        pair = _pair(item["source_language"], item["target_language"], "$[%d]" % index)
        reviewers = _strings(item["reviewer_ids"], "$[%d].reviewer_ids" % index, allow_empty=False)
        blinded = _boolean(item["blinded"], "$[%d].blinded" % index)
        raw_confidence = _integer(
            item["raw_confidence_basis_points"],
            "$[%d].raw_confidence_basis_points" % index,
            0,
            10000,
        )
        correct = _boolean(item["correct"], "$[%d].correct" % index)
        if len(reviewers) < 2 or not blinded:
            continue
        by_pair[pair].append(
            {
                "raw": raw_confidence,
                "correct": correct,
            }
        )
    pair_reports: Dict[str, Any] = {}
    for pair in DIRECTED_LANGUAGE_PAIRS:
        pair_key = "%s>%s" % pair
        values = by_pair.get(pair, [])
        positives = sum(int(item["correct"]) for item in values)
        sufficient = (
            len(values) >= MIN_CALIBRATION_ITEMS_PER_PAIR
            and positives > 0
            and positives < len(values)
        )
        bin_counts = [0] * CALIBRATION_BIN_COUNT
        successes = [0] * CALIBRATION_BIN_COUNT
        raw_sums = [0] * CALIBRATION_BIN_COUNT
        brier_numerator = 0
        ece_numerator = 0
        for item in values:
            raw = int(item["raw"])
            bin_index = min(CALIBRATION_BIN_COUNT - 1, raw * CALIBRATION_BIN_COUNT // 10001)
            bin_counts[bin_index] += 1
            successes[bin_index] += int(item["correct"])
            raw_sums[bin_index] += raw
            outcome = 10000 if item["correct"] else 0
            brier_numerator += (raw - outcome) ** 2
        for count, success, raw_sum in zip(bin_counts, successes, raw_sums):
            if count:
                empirical = (success * 10000 + count // 2) // count
                mean_raw = (raw_sum + count // 2) // count
                ece_numerator += count * abs(empirical - mean_raw)
        base_bins = [
            {"first_bin": index, "last_bin": index, "count": bin_counts[index], "successes": successes[index]}
            for index in range(CALIBRATION_BIN_COUNT)
        ]
        calibrator = _pool_monotonic(base_bins) if sufficient else []
        pair_reports[pair_key] = {
            "status": "pair_calibrated" if sufficient else "pair_uncalibrated",
            "sample_count": len(values),
            "correct_count": positives,
            "incorrect_count": len(values) - positives,
            "brier_basis_points": (
                0 if not values else (brier_numerator + len(values) * 5000) // (len(values) * 10000)
            ),
            "expected_calibration_error_basis_points": (
                0 if not values else (ece_numerator + len(values) // 2) // len(values)
            ),
            "bins": [
                {
                    "bin": index,
                    "count": bin_counts[index],
                    "successes": successes[index],
                    "mean_raw_basis_points": (
                        None
                        if bin_counts[index] == 0
                        else (raw_sums[index] + bin_counts[index] // 2) // bin_counts[index]
                    ),
                }
                for index in range(CALIBRATION_BIN_COUNT)
            ],
            "monotonic_calibrator": calibrator,
            "cross_pair_borrowing": False,
            "automatic_promotion_allowed": False,
        }
    result = {
        "schema_version": CALIBRATION_SCHEMA,
        "input_count": len(rows),
        "accepted_reviewed_count": sum(len(value) for value in by_pair.values()),
        "minimum_items_per_pair": MIN_CALIBRATION_ITEMS_PER_PAIR,
        "bin_count": CALIBRATION_BIN_COUNT,
        "pair_reports": pair_reports,
        "uncalibrated_pairs_require_review": True,
        "automatic_promotion_allowed": False,
        "claim_boundary": "pair_specific_engineering_calibration_not_bilingual_acceptance",
    }
    result["report_sha256"] = _digest(result)
    return result


def _ratio_basis_points(numerator: int, denominator: int) -> int:
    return 0 if denominator == 0 else (numerator * 10000 + denominator // 2) // denominator


def _wilson_interval_basis_points(successes: int, count: int) -> List[int]:
    """Integer-only 95% Wilson interval for a binomial proportion."""

    if count == 0:
        return [0, 10000]
    scale = 10000
    z = 19600
    z_squared = z * z
    denominator = count * scale * scale + z_squared
    center = (
        (2 * successes * scale * scale + z_squared) * scale + denominator
    ) // (2 * denominator)
    radical_numerator = (
        4 * scale * scale * successes * (count - successes)
        + z_squared * count
    )
    half_squared_numerator = z_squared * scale * scale * radical_numerator
    half_squared_denominator = 4 * count * denominator * denominator
    quotient = (
        half_squared_numerator + half_squared_denominator - 1
    ) // half_squared_denominator
    half = math.isqrt(quotient)
    if half * half < quotient:
        half += 1
    return [max(0, center - half), min(10000, center + half)]


def _binary_score_metrics(
    rows: Sequence[Mapping[str, Any]], score_field: str, top_k: int
) -> Dict[str, Any]:
    ordered = sorted(
        rows,
        key=lambda item: (-int(item[score_field]), str(item["item_id"])),
    )
    selected = ordered[: min(top_k, len(ordered))]
    positives = sum(int(item["correct"]) for item in ordered)
    selected_positives = sum(int(item["correct"]) for item in selected)
    precision = _ratio_basis_points(selected_positives, len(selected))
    recall = _ratio_basis_points(selected_positives, positives)
    precision_sum = 0
    seen_positive = 0
    brier_numerator = 0
    bin_counts = [0] * CALIBRATION_BIN_COUNT
    bin_successes = [0] * CALIBRATION_BIN_COUNT
    bin_raw_sums = [0] * CALIBRATION_BIN_COUNT
    for index, item in enumerate(ordered, 1):
        correct = int(item["correct"])
        if correct:
            seen_positive += 1
            precision_sum += _ratio_basis_points(seen_positive, index)
        score = int(item[score_field])
        outcome = 10000 if correct else 0
        brier_numerator += (score - outcome) ** 2
        bin_index = min(CALIBRATION_BIN_COUNT - 1, score * CALIBRATION_BIN_COUNT // 10001)
        bin_counts[bin_index] += 1
        bin_successes[bin_index] += correct
        bin_raw_sums[bin_index] += score
    ece_numerator = 0
    for count, successes, raw_sum in zip(bin_counts, bin_successes, bin_raw_sums):
        if count:
            ece_numerator += count * abs(
                _ratio_basis_points(successes, count)
                - (raw_sum + count // 2) // count
            )
    return {
        "sample_count": len(ordered),
        "positive_count": positives,
        "top_k": min(top_k, len(ordered)),
        "precision_at_k_basis_points": precision,
        "precision_at_k_95_interval_basis_points": _wilson_interval_basis_points(
            selected_positives, len(selected)
        ),
        "recall_on_known_cases_basis_points": recall,
        "pr_auc_basis_points": (
            0 if positives == 0 else (precision_sum + positives // 2) // positives
        ),
        "brier_basis_points": (
            0
            if not ordered
            else (brier_numerator + len(ordered) * 5000)
            // (len(ordered) * 10000)
        ),
        "expected_calibration_error_basis_points": (
            0 if not ordered else (ece_numerator + len(ordered) // 2) // len(ordered)
        ),
    }


def evaluate_held_out_confidence(
    rows: Sequence[Mapping[str, Any]], *, top_k: int = 10
) -> Dict[str, Any]:
    """Report held-out pair/domain metrics, baselines, and safe disabled states."""

    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 1000:
        _fail("top_k", "$.top_k", "must be an integer from 1 through 1000")
    accepted: List[Dict[str, Any]] = []
    rejected: Dict[str, int] = defaultdict(int)
    seen = set()
    for index, raw in enumerate(rows):
        path = "$[%d]" % index
        item = _mapping(raw, path)
        fields = {
            "item_id",
            "source_language",
            "target_language",
            "domain",
            "split",
            "method_confidence_basis_points",
            "missing_edge_baseline_basis_points",
            "token_length_baseline_basis_points",
            "correct",
            "reviewer_ids",
            "blinded",
            "label_status",
            "snapshot_ids",
            "label_set_version",
            "method_version",
        }
        _closed(item, fields, path)
        item_id = _text(item["item_id"], path + ".item_id")
        if item_id in seen:
            _fail("unique", "$", "contains duplicate evaluation item_id")
        seen.add(item_id)
        source, target = _pair(item["source_language"], item["target_language"], path)
        normalized = {
            "item_id": item_id,
            "source_language": source,
            "target_language": target,
            "domain": _text(item["domain"], path + ".domain"),
            "split": _text(item["split"], path + ".split"),
            "method_confidence_basis_points": _integer(
                item["method_confidence_basis_points"], path + ".method_confidence_basis_points", 0, 10000
            ),
            "missing_edge_baseline_basis_points": _integer(
                item["missing_edge_baseline_basis_points"], path + ".missing_edge_baseline_basis_points", 0, 10000
            ),
            "token_length_baseline_basis_points": _integer(
                item["token_length_baseline_basis_points"], path + ".token_length_baseline_basis_points", 0, 10000
            ),
            "correct": _boolean(item["correct"], path + ".correct"),
            "reviewer_ids": sorted(_strings(item["reviewer_ids"], path + ".reviewer_ids", allow_empty=False)),
            "blinded": _boolean(item["blinded"], path + ".blinded"),
            "label_status": _text(item["label_status"], path + ".label_status"),
            "snapshot_ids": sorted(_strings(item["snapshot_ids"], path + ".snapshot_ids", allow_empty=False)),
            "label_set_version": _text(item["label_set_version"], path + ".label_set_version"),
            "method_version": _text(item["method_version"], path + ".method_version"),
        }
        if normalized["split"] != "held_out":
            rejected["not_held_out"] += 1
            continue
        if normalized["label_status"] != "human_adjudicated_gold":
            rejected["not_human_adjudicated_gold"] += 1
            continue
        if len(normalized["reviewer_ids"]) < 2:
            rejected["fewer_than_two_independent_reviewers"] += 1
            continue
        if not normalized["blinded"]:
            rejected["not_blinded"] += 1
            continue
        accepted.append(normalized)
    groups: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for item in accepted:
        groups[(item["source_language"], item["target_language"], item["domain"])].append(item)
    reports: Dict[str, Any] = {}
    minimum_precision = 8000
    for group, values in sorted(groups.items()):
        source, target, domain = group
        method_metrics = _binary_score_metrics(values, "method_confidence_basis_points", top_k)
        missing_edge_metrics = _binary_score_metrics(values, "missing_edge_baseline_basis_points", top_k)
        token_length_metrics = _binary_score_metrics(values, "token_length_baseline_basis_points", top_k)
        base_calibration = calibrate_confidence(
            [
                {
                    "item_id": item["item_id"],
                    "source_language": source,
                    "target_language": target,
                    "raw_confidence_basis_points": item["method_confidence_basis_points"],
                    "correct": item["correct"],
                    "reviewer_ids": item["reviewer_ids"],
                    "blinded": item["blinded"],
                }
                for item in values
            ]
        )["pair_reports"]["%s>%s" % (source, target)]
        precision_gate = method_metrics["precision_at_k_basis_points"] >= minimum_precision
        calibrated = base_calibration["status"] == "pair_calibrated" and precision_gate
        reports["%s>%s|%s" % group] = {
            "status": "pair_domain_calibrated" if calibrated else "pair_domain_uncalibrated",
            "method": method_metrics,
            "baselines": {
                "missing_edge": missing_edge_metrics,
                "token_length": token_length_metrics,
            },
            "calibrator": base_calibration["monotonic_calibrator"] if calibrated else [],
            "minimum_held_out_precision_at_k_basis_points": minimum_precision,
            "precision_gate_passed": precision_gate,
            "method_versions": sorted({item["method_version"] for item in values}),
            "label_set_versions": sorted({item["label_set_version"] for item in values}),
            "snapshot_ids": sorted({snapshot for item in values for snapshot in item["snapshot_ids"]}),
            "item_ids": sorted(item["item_id"] for item in values),
            "drift_status": (
                "stable_single_version"
                if len({item["method_version"] for item in values}) == 1
                and len({item["label_set_version"] for item in values}) == 1
                else "mixed_versions_review_required"
            ),
            "cross_pair_or_domain_borrowing": False,
            "review_required": True,
            "automatic_promotion_allowed": False,
        }
    pair_status = {
        "%s>%s" % pair: (
            "pair_calibrated"
            if any(
                key.startswith("%s>%s|" % pair)
                and report["status"] == "pair_domain_calibrated"
                for key, report in reports.items()
            )
            else "pair_uncalibrated"
        )
        for pair in DIRECTED_LANGUAGE_PAIRS
    }
    manifest = sorted(accepted, key=lambda item: item["item_id"])
    result = {
        "schema_version": HELD_OUT_CALIBRATION_SCHEMA,
        "input_count": len(rows),
        "accepted_held_out_count": len(accepted),
        "rejected": dict(sorted(rejected.items())),
        "top_k": top_k,
        "minimum_items_per_pair_domain": MIN_CALIBRATION_ITEMS_PER_PAIR,
        "minimum_precision_at_k_basis_points": minimum_precision,
        "pair_domain_reports": reports,
        "pair_status": pair_status,
        "input_manifest_sha256": _digest(manifest),
        "score_role": "rank_feature_only_not_truth_judge_not_learning_value",
        "uncalibrated_pairs_require_review": True,
        "automatic_promotion_allowed": False,
        "claim_boundary": "held_out_engineering_evaluation_not_linguistic_or_teaching_acceptance",
    }
    result["report_sha256"] = _digest(result)
    return result


def apply_pair_domain_calibration(
    report: Mapping[str, Any],
    source_language: str,
    target_language: str,
    domain: str,
    raw_basis_points: int,
) -> Dict[str, Any]:
    """Apply only the exact held-out pair/domain calibrator; never borrow."""

    pair = _pair(source_language, target_language, "$")
    selected_domain = _text(domain, "$.domain")
    raw = _integer(raw_basis_points, "$.raw_basis_points", 0, 10000)
    item = dict(_mapping(report, "$.report"))
    supplied = item.pop("report_sha256", None)
    if item.get("schema_version") != HELD_OUT_CALIBRATION_SCHEMA or supplied != _digest(item):
        _fail("calibration_report", "$.report", "does not verify")
    pair_report = item["pair_domain_reports"].get("%s>%s|%s" % (pair[0], pair[1], selected_domain))
    if not isinstance(pair_report, Mapping) or pair_report.get("status") != "pair_domain_calibrated":
        return {
            "status": "pair_domain_uncalibrated",
            "raw_basis_points": raw,
            "calibrated_basis_points": raw,
            "review_required": True,
            "automatic_promotion_allowed": False,
        }
    bin_index = min(CALIBRATION_BIN_COUNT - 1, raw * CALIBRATION_BIN_COUNT // 10001)
    selected = next(
        value for value in pair_report["calibrator"] if int(value["bin"]) == bin_index
    )
    return {
        "status": "pair_domain_calibrated",
        "raw_basis_points": raw,
        "calibrated_basis_points": int(selected["calibrated_basis_points"]),
        "review_required": True,
        "automatic_promotion_allowed": False,
    }


def apply_pair_calibration(
    report: Mapping[str, Any], source_language: str, target_language: str, raw_basis_points: int
) -> Dict[str, Any]:
    pair = _pair(source_language, target_language, "$")
    raw = _integer(raw_basis_points, "$.raw_basis_points", 0, 10000)
    item = _mapping(report, "$.report")
    supplied = item.get("report_sha256")
    basis = dict(item)
    basis.pop("report_sha256", None)
    if item.get("schema_version") != CALIBRATION_SCHEMA or supplied != _digest(basis):
        _fail("calibration_report", "$.report", "does not verify")
    pair_report = _mapping(item["pair_reports"]["%s>%s" % pair], "$.report.pair")
    if pair_report["status"] != "pair_calibrated":
        return {
            "status": "pair_uncalibrated",
            "raw_basis_points": raw,
            "calibrated_basis_points": raw,
            "review_required": True,
            "automatic_promotion_allowed": False,
        }
    bin_index = min(CALIBRATION_BIN_COUNT - 1, raw * CALIBRATION_BIN_COUNT // 10001)
    selected = next(
        item for item in pair_report["monotonic_calibrator"] if int(item["bin"]) == bin_index
    )
    return {
        "status": "pair_calibrated",
        "raw_basis_points": raw,
        "calibrated_basis_points": int(selected["calibrated_basis_points"]),
        "review_required": True,
        "automatic_promotion_allowed": False,
    }


def triage_ranking(ranking: Mapping[str, Any]) -> Dict[str, Any]:
    """Route ranked candidates without performing a curator decision."""

    item = validate_ranking_receipt(ranking)
    supplied = item["projection_sha256"]
    rows: List[Dict[str, Any]] = []
    for row in item["rows"]:
        truth = row["truth_status"]
        review = row["review_status"]
        obligations = list(row["evidence_obligations"])
        blocking = bool(row["blocking_counterevidence"])
        calibration = row["calibration_status"]
        if truth == "resource_gap":
            status = "data_repair"
        elif blocking or review == "adjudication_required":
            status = "adjudication_required"
        elif obligations:
            status = "evidence_pending"
        elif calibration != "pair_calibrated":
            status = "calibration_pending"
        elif review != "bilingual_reviewed_candidate":
            status = "bilingual_review_required"
        elif truth == "reviewed_expression_opportunity":
            status = "card_candidate_ready"
        else:
            status = "benchmark_pending"
        rows.append(
            {
                "opportunity_id": row["opportunity_id"],
                "rank_position": row["rank_position"],
                "triage_status": status,
                "route": "data_repair" if status == "data_repair" else "private_curator_queue",
                "decision_recorded": False,
                "candidate_only": True,
                "accepted_for_teaching": False,
            }
        )
    for exclusion in item["excluded_rows"]:
        row = exclusion["score"]
        reasons = set(exclusion["reason_codes"])
        if "resource_gap_or_incomplete" in reasons:
            status = "data_repair"
            route = "data_repair"
        elif "blocking_counterevidence" in reasons:
            status = "adjudication_required"
            route = "private_curator_queue"
        elif "superseded_candidate" in reasons or "duplicate_candidate" in reasons:
            status = "superseded"
            route = "private_curator_queue"
        else:
            status = "deferred"
            route = "private_curator_queue"
        rows.append(
            {
                "opportunity_id": row["opportunity_id"],
                "rank_position": None,
                "triage_status": status,
                "route": route,
                "decision_recorded": False,
                "candidate_only": True,
                "accepted_for_teaching": False,
            }
        )
    rows.sort(
        key=lambda row: (
            row["rank_position"] is None,
            row["rank_position"] if row["rank_position"] is not None else 0,
            row["opportunity_id"],
        )
    )
    result = {
        "schema_version": TRIAGE_SCHEMA,
        "ranking_sha256": supplied,
        "row_count": len(rows),
        "rows": rows,
        "projection_only": True,
        "append_only_decision_required": True,
        "automatic_card_creation": False,
        "accepted_for_teaching": False,
    }
    result["projection_sha256"] = _digest(result)
    return result


__all__ = [
    "BENCHMARK_SCHEMA",
    "BENCHMARK_PROTOCOL_SCHEMA",
    "CALIBRATION_SCHEMA",
    "HELD_OUT_CALIBRATION_SCHEMA",
    "OpportunityEvaluationError",
    "RANKING_SCHEMA",
    "TRIAGE_SCHEMA",
    "VALUE_POLICY_SCHEMA",
    "VALUE_SCORE_SCHEMA",
    "apply_pair_calibration",
    "apply_pair_domain_calibration",
    "benchmark_classifier",
    "benchmark_protocol",
    "calibrate_confidence",
    "evaluate_held_out_confidence",
    "rank_opportunities",
    "score_opportunity",
    "triage_ranking",
    "validate_ranking_receipt",
    "validate_value_score",
    "value_policy",
]
