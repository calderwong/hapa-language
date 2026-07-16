"""Deterministic expression-gap candidate ensemble and realization classifier.

The engine consumes only the local immutable indexes in
``opportunity_evidence``.  It never performs network I/O, never treats a
missing title/edge as lexical absence, never routes through English, and never
creates or publishes a Hapa Card.  Synthetic fixtures can exercise every
branch, but their classifications are permanently ineligible for production
opportunity revisions.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .evidence_catalog import catalog_digest
from .opportunity_evidence import (
    ALIGNMENT_RELATIONSHIPS,
    ARTIFACT_FLAGS,
    CORE_LANGUAGES,
    ENTITY_KINDS,
    EXECUTION_MODES,
    GENERATOR_FAMILY_IDS,
    GENERATOR_FAMILY_STATUSES,
    OpportunityEvidenceError,
    OpportunityEvidenceIndex,
    build_production_readiness_report,
)
from .opportunity_taxonomy import (
    DIRECTED_LANGUAGE_PAIRS,
    TARGET_REALIZATIONS,
    make_opportunity_id,
)


GAP_CANDIDATE_SCHEMA = "hapa.language.gap-candidate.v1"
GAP_FILTER_SCHEMA = "hapa.language.gap-artifact-filter.v1"
GAP_CLASSIFICATION_SCHEMA = "hapa.language.gap-realization-classification.v1"
ENSEMBLE_RUN_SCHEMA = "hapa.language.gap-candidate-ensemble.v1"

CANDIDATE_EVIDENCE_STATES = (
    "evidence_candidate",
    "mapping_gap_candidate",
    "resource_gap",
)
FILTER_DECISIONS = ("pass", "review_required", "blocked")
FILTER_SEVERITIES = ("blocking", "review")
CLASSIFICATION_TRUTH_STATES = (
    "not_applicable_synthetic_fixture",
    "mapping_gap_candidate",
    "lexical_gap_hypothesis",
    "resource_gap",
)
CLASSIFICATION_REVIEW_STATES = (
    "not_applicable_synthetic_fixture",
    "evidence_pending",
    "bilingual_review_required",
    "adjudication_required",
)
CLASSIFICATION_ROUTES = (
    "fixture_test_only",
    "opportunity_review",
    "data_repair",
)

MAX_SOURCE_SENSES_PER_LANGUAGE = 100
MAX_ALIGNMENTS_PER_CANDIDATE = 500
MAX_USAGE_PER_TARGET_SENSE = 100
MAX_USAGE_PER_CANDIDATE = 500

_EXCLUDED_ENTITY_KINDS = frozenset(
    {
        "encyclopedia_entity",
        "proper_name",
        "person",
        "organization",
        "place",
        "file",
        "category",
        "template",
        "redirect",
        "disambiguation",
        "list",
        "markup_artifact",
        "unknown",
    }
)
_SENSE_ENTITY_KINDS = frozenset(
    {"lexical_entry", "multiword_expression", "morphological_construction"}
)
_USAGE_ENTITY_KINDS = frozenset({"usage_context"})
_ALIGNMENT_ENTITY_KINDS = frozenset({"lexical_mapping"})
_RELATIONSHIP_TO_REALIZATION = {
    "broader": "broader",
    "narrower": "narrower",
    "partial_overlap": "partial_overlap",
    "target_colexifies_senses": "target_colexifies_senses",
}


class GapDiscoveryError(ValueError):
    """Stable rejection at the deterministic discovery boundary."""

    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__("%s at %s: %s" % (code, path, message))
        self.code = code
        self.path = path


def _fail(code: str, path: str, message: str) -> None:
    raise GapDiscoveryError(code, path, message)


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8", "strict")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise GapDiscoveryError(
            "canonical_json", "$", "value must be finite UTF-8 JSON"
        ) from exc


def _record_digest(domain: str, value: Mapping[str, Any]) -> str:
    marker = domain.encode("ascii")
    payload = _canonical_json(dict(value))
    digest = hashlib.sha256()
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)
    return digest.hexdigest()


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("type", path, "must be an object")
    return value


def _closed(value: Mapping[str, Any], fields: Sequence[str], path: str) -> None:
    expected = set(fields)
    missing = sorted(expected - set(value))
    extra = sorted(set(value) - expected)
    if missing:
        _fail("required", path, "missing %s" % ", ".join(missing))
    if extra:
        _fail("unknown_field", path, "unknown %s" % ", ".join(extra))


def _text(value: Any, path: str, *, max_length: int = 512) -> str:
    if not isinstance(value, str) or not value or len(value) > max_length or "\x00" in value:
        _fail("text", path, "must be bounded non-empty UTF-8 text")
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise GapDiscoveryError("utf8", path, "must be Unicode scalar text") from exc
    return value


def _enum(value: Any, allowed: Sequence[str], path: str) -> str:
    selected = _text(value, path, max_length=128)
    if selected not in allowed:
        _fail("enum", path, "has an unsupported value")
    return selected


def _language(value: Any, path: str) -> str:
    return _enum(value, CORE_LANGUAGES, path)


def _integer(value: Any, path: str, *, minimum: int = 0, maximum: int = 10_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        _fail("range", path, "must be an integer from %d to %d" % (minimum, maximum))
    return value


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail("boolean", path, "must be boolean")
    return value


def _strings(
    value: Any,
    path: str,
    *,
    allowed: Optional[Sequence[str]] = None,
    max_items: int = 1_000,
) -> List[str]:
    if not isinstance(value, list) or len(value) > max_items:
        _fail("array", path, "must be an array with at most %d items" % max_items)
    result = [_text(item, "%s[%d]" % (path, index)) for index, item in enumerate(value)]
    if len(result) != len(set(result)):
        _fail("unique", path, "must not contain duplicates")
    if allowed is not None and not set(result).issubset(set(allowed)):
        _fail("enum", path, "contains an unsupported value")
    return sorted(result)


def _extensions(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    if len(_canonical_json(dict(item))) > 65_536:
        _fail("bounded_extensions", path, "exceeds 65536 bytes")
    return copy.deepcopy(dict(item))


def _signal_counts(value: Any, path: str) -> Dict[str, int]:
    item = _mapping(value, path)
    fields = (
        "supporting_alignment_count",
        "target_sense_count",
        "usage_evidence_count",
        "counterevidence_count",
        "lexical_independence_count",
        "usage_independence_count",
        "frequency_observation_count",
        "dispersion_observation_count",
        "explicit_variant_count",
        "generator_signal_count",
        "unavailable_generator_count",
    )
    _closed(item, fields, path)
    return {
        field: _integer(item[field], "%s.%s" % (path, field), maximum=100_000)
        for field in fields
    }


def _generator_family(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "family_id",
        "status",
        "signal_ids",
        "signal_count",
        "metric_basis_points",
        "model_score",
        "reason",
    )
    _closed(item, fields, path)
    family_id = _enum(item["family_id"], GENERATOR_FAMILY_IDS, "%s.family_id" % path)
    status = _enum(item["status"], GENERATOR_FAMILY_STATUSES, "%s.status" % path)
    signal_ids = _strings(item["signal_ids"], "%s.signal_ids" % path)
    signal_count = _integer(
        item["signal_count"], "%s.signal_count" % path, maximum=100_000
    )
    if signal_count != len(signal_ids):
        _fail("signal_count", "%s.signal_count" % path, "must match signal IDs")
    metric = item["metric_basis_points"]
    if metric is not None:
        metric = _integer(metric, "%s.metric_basis_points" % path, maximum=10_000)
    model_score = item["model_score"]
    if model_score is not None:
        _fail("model_score", "%s.model_score" % path, "no local model score is implemented")
    if family_id == "local_embedding_csls_stability":
        if status != "unavailable_resource_gap" or signal_ids or metric is not None:
            _fail(
                "embedding_resource_gap",
                path,
                "local embedding/CSLS must remain unavailable with no score",
            )
    return {
        "family_id": family_id,
        "status": status,
        "signal_ids": signal_ids,
        "signal_count": signal_count,
        "metric_basis_points": metric,
        "model_score": None,
        "reason": _text(item["reason"], "%s.reason" % path, max_length=1024),
    }


def validate_gap_candidate(value: Any, path: str = "$") -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "candidate_id",
        "mode",
        "source_language",
        "target_language",
        "source_sense_id",
        "source_sense_version",
        "source_part_of_speech",
        "scope_id",
        "target_sense_ids",
        "lexical_alignment_ids",
        "usage_evidence_ids",
        "counterevidence_ids",
        "lexical_independence_keys",
        "usage_independence_keys",
        "usage_branches",
        "alignment_relationships",
        "signal_counts",
        "ensemble_methods",
        "generator_families",
        "evidence_status",
        "evidence_obligations",
        "query_truncated",
        "claim_status",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "extensions",
        "candidate_sha256",
    )
    _closed(item, fields, path)
    if item["schema_version"] != GAP_CANDIDATE_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    mode = _enum(item["mode"], EXECUTION_MODES, "%s.mode" % path)
    source_language = _language(item["source_language"], "%s.source_language" % path)
    target_language = _language(item["target_language"], "%s.target_language" % path)
    if source_language == target_language:
        _fail("directed_pair", path, "source and target languages must differ")
    relationships = _strings(
        item["alignment_relationships"],
        "%s.alignment_relationships" % path,
        allowed=ALIGNMENT_RELATIONSHIPS,
    )
    usage_branches = _strings(
        item["usage_branches"],
        "%s.usage_branches" % path,
        allowed=tuple(
            label
            for label in TARGET_REALIZATIONS
            if label not in {"broader", "narrower", "partial_overlap", "target_colexifies_senses", "no_evidence", "resource_gap"}
        ),
    )
    raw_families = item["generator_families"]
    if not isinstance(raw_families, list):
        _fail("array", "%s.generator_families" % path, "must be an array")
    generator_families = [
        _generator_family(
            family, "%s.generator_families[%d]" % (path, index)
        )
        for index, family in enumerate(raw_families)
    ]
    if tuple(family["family_id"] for family in generator_families) != GENERATOR_FAMILY_IDS:
        _fail(
            "generator_family_closure",
            "%s.generator_families" % path,
            "must retain the exact ordered eight-family closure",
        )
    candidate = {
        "schema_version": GAP_CANDIDATE_SCHEMA,
        "candidate_id": _text(item["candidate_id"], "%s.candidate_id" % path),
        "mode": mode,
        "source_language": source_language,
        "target_language": target_language,
        "source_sense_id": _text(item["source_sense_id"], "%s.source_sense_id" % path),
        "source_sense_version": _text(
            item["source_sense_version"], "%s.source_sense_version" % path
        ),
        "source_part_of_speech": _text(
            item["source_part_of_speech"], "%s.source_part_of_speech" % path
        ),
        "scope_id": _text(item["scope_id"], "%s.scope_id" % path),
        "target_sense_ids": _strings(item["target_sense_ids"], "%s.target_sense_ids" % path),
        "lexical_alignment_ids": _strings(
            item["lexical_alignment_ids"], "%s.lexical_alignment_ids" % path
        ),
        "usage_evidence_ids": _strings(
            item["usage_evidence_ids"], "%s.usage_evidence_ids" % path
        ),
        "counterevidence_ids": _strings(
            item["counterevidence_ids"], "%s.counterevidence_ids" % path
        ),
        "lexical_independence_keys": _strings(
            item["lexical_independence_keys"], "%s.lexical_independence_keys" % path
        ),
        "usage_independence_keys": _strings(
            item["usage_independence_keys"], "%s.usage_independence_keys" % path
        ),
        "usage_branches": usage_branches,
        "alignment_relationships": relationships,
        "signal_counts": _signal_counts(item["signal_counts"], "%s.signal_counts" % path),
        "ensemble_methods": _strings(
            item["ensemble_methods"], "%s.ensemble_methods" % path
        ),
        "generator_families": generator_families,
        "evidence_status": _enum(
            item["evidence_status"], CANDIDATE_EVIDENCE_STATES, "%s.evidence_status" % path
        ),
        "evidence_obligations": _strings(
            item["evidence_obligations"], "%s.evidence_obligations" % path
        ),
        "query_truncated": _boolean(item["query_truncated"], "%s.query_truncated" % path),
        "claim_status": _text(item["claim_status"], "%s.claim_status" % path),
        "candidate_only": _boolean(item["candidate_only"], "%s.candidate_only" % path),
        "accepted_for_teaching": _boolean(
            item["accepted_for_teaching"], "%s.accepted_for_teaching" % path
        ),
        "publication_status": _text(
            item["publication_status"], "%s.publication_status" % path
        ),
        "extensions": _extensions(item["extensions"], "%s.extensions" % path),
        "candidate_sha256": _text(
            item["candidate_sha256"], "%s.candidate_sha256" % path, max_length=64
        ),
    }
    if not candidate["candidate_only"] or candidate["accepted_for_teaching"]:
        _fail("authority", path, "discovery output must remain candidate-only")
    if candidate["publication_status"] != "not_published":
        _fail("authority", "%s.publication_status" % path, "must remain not_published")
    source_sense = {
        "lexical_sense_id": candidate["source_sense_id"],
        "version": candidate["source_sense_version"],
        "language": source_language,
        "part_of_speech": candidate["source_part_of_speech"],
    }
    expected_id = make_opportunity_id(
        source_language, target_language, source_sense, candidate["scope_id"]
    )
    if candidate["candidate_id"] != expected_id:
        _fail("candidate_identity", "%s.candidate_id" % path, "does not bind the directed source-sense identity")
    expected_digest = candidate.pop("candidate_sha256")
    actual_digest = _record_digest("hapa.language.gap-candidate.v1", candidate)
    candidate["candidate_sha256"] = expected_digest
    if expected_digest != actual_digest:
        _fail("candidate_digest", "%s.candidate_sha256" % path, "does not bind the candidate")
    counts = candidate["signal_counts"]
    if counts["target_sense_count"] != len(candidate["target_sense_ids"]):
        _fail("signal_count", "%s.signal_counts" % path, "target-sense count drift")
    if counts["supporting_alignment_count"] != len(candidate["lexical_alignment_ids"]):
        _fail("signal_count", "%s.signal_counts" % path, "alignment count drift")
    if counts["usage_evidence_count"] != len(candidate["usage_evidence_ids"]):
        _fail("signal_count", "%s.signal_counts" % path, "usage count drift")
    if counts["counterevidence_count"] != len(candidate["counterevidence_ids"]):
        _fail("signal_count", "%s.signal_counts" % path, "counterevidence count drift")
    generator_signal_count = sum(
        family["signal_count"]
        for family in candidate["generator_families"]
        if family["status"] in {"evaluated_signal", "synthetic_fixture_signal"}
    )
    if counts["generator_signal_count"] != generator_signal_count:
        _fail("signal_count", "%s.signal_counts" % path, "generator signal count drift")
    unavailable_count = sum(
        family["status"] == "unavailable_resource_gap"
        for family in candidate["generator_families"]
    )
    if counts["unavailable_generator_count"] != unavailable_count:
        _fail("signal_count", "%s.signal_counts" % path, "unavailable generator count drift")
    return candidate


def _reason(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = ("code", "severity", "record_ids", "detail")
    _closed(item, fields, path)
    return {
        "code": _text(item["code"], "%s.code" % path),
        "severity": _enum(item["severity"], FILTER_SEVERITIES, "%s.severity" % path),
        "record_ids": _strings(item["record_ids"], "%s.record_ids" % path),
        "detail": _text(item["detail"], "%s.detail" % path, max_length=1024),
    }


def validate_gap_filter_result(value: Any, path: str = "$") -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "candidate_id",
        "mode",
        "decision",
        "reasons",
        "eligible_for_classification",
        "eligible_for_card_drafting",
        "entity_records_checked",
        "namespace_records_checked",
        "artifact_records_checked",
        "claim_status",
        "accepted_for_teaching",
        "publication_side_effect",
        "filter_sha256",
    )
    _closed(item, fields, path)
    if item["schema_version"] != GAP_FILTER_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    reasons_raw = item["reasons"]
    if not isinstance(reasons_raw, list) or len(reasons_raw) > 1_000:
        _fail("array", "%s.reasons" % path, "must be a bounded array")
    reasons = [
        _reason(reason, "%s.reasons[%d]" % (path, index))
        for index, reason in enumerate(reasons_raw)
    ]
    reasons.sort(key=lambda reason: (reason["severity"], reason["code"], reason["record_ids"]))
    normalized = {
        "schema_version": GAP_FILTER_SCHEMA,
        "candidate_id": _text(item["candidate_id"], "%s.candidate_id" % path),
        "mode": _enum(item["mode"], EXECUTION_MODES, "%s.mode" % path),
        "decision": _enum(item["decision"], FILTER_DECISIONS, "%s.decision" % path),
        "reasons": reasons,
        "eligible_for_classification": _boolean(
            item["eligible_for_classification"], "%s.eligible_for_classification" % path
        ),
        "eligible_for_card_drafting": _boolean(
            item["eligible_for_card_drafting"], "%s.eligible_for_card_drafting" % path
        ),
        "entity_records_checked": _integer(
            item["entity_records_checked"], "%s.entity_records_checked" % path, maximum=100_000
        ),
        "namespace_records_checked": _integer(
            item["namespace_records_checked"], "%s.namespace_records_checked" % path, maximum=100_000
        ),
        "artifact_records_checked": _integer(
            item["artifact_records_checked"], "%s.artifact_records_checked" % path, maximum=100_000
        ),
        "claim_status": _text(item["claim_status"], "%s.claim_status" % path),
        "accepted_for_teaching": _boolean(
            item["accepted_for_teaching"], "%s.accepted_for_teaching" % path
        ),
        "publication_side_effect": _boolean(
            item["publication_side_effect"], "%s.publication_side_effect" % path
        ),
        "filter_sha256": _text(
            item["filter_sha256"], "%s.filter_sha256" % path, max_length=64
        ),
    }
    if normalized["eligible_for_card_drafting"] or normalized["accepted_for_teaching"] or normalized["publication_side_effect"]:
        _fail("authority", path, "filter cannot draft, accept, or publish")
    has_blocking = any(reason["severity"] == "blocking" for reason in reasons)
    expected_decision = "blocked" if has_blocking else ("review_required" if reasons else "pass")
    if normalized["decision"] != expected_decision:
        _fail("filter_decision", "%s.decision" % path, "does not match reasons")
    if normalized["eligible_for_classification"] != (not has_blocking):
        _fail("filter_decision", "%s.eligible_for_classification" % path, "does not match blocking reasons")
    expected_digest = normalized.pop("filter_sha256")
    actual_digest = _record_digest("hapa.language.gap-artifact-filter.v1", normalized)
    normalized["filter_sha256"] = expected_digest
    if expected_digest != actual_digest:
        _fail("filter_digest", "%s.filter_sha256" % path, "does not bind the filter result")
    return normalized


def validate_gap_classification(value: Any, path: str = "$") -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "candidate_id",
        "mode",
        "target_realization",
        "taxonomy_truth_status",
        "review_status",
        "route",
        "evidence_obligations",
        "lexical_evidence_ids",
        "usage_evidence_ids",
        "counterevidence_ids",
        "lexical_independence_keys",
        "usage_independence_keys",
        "classification_basis",
        "scientific_confidence_status",
        "claim_status",
        "eligible_for_opportunity_revision",
        "eligible_for_card_drafting",
        "candidate_only",
        "accepted_for_teaching",
        "publication_status",
        "publication_side_effect",
        "classification_sha256",
    )
    _closed(item, fields, path)
    if item["schema_version"] != GAP_CLASSIFICATION_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    normalized = {
        "schema_version": GAP_CLASSIFICATION_SCHEMA,
        "candidate_id": _text(item["candidate_id"], "%s.candidate_id" % path),
        "mode": _enum(item["mode"], EXECUTION_MODES, "%s.mode" % path),
        "target_realization": _enum(
            item["target_realization"], TARGET_REALIZATIONS, "%s.target_realization" % path
        ),
        "taxonomy_truth_status": _enum(
            item["taxonomy_truth_status"],
            CLASSIFICATION_TRUTH_STATES,
            "%s.taxonomy_truth_status" % path,
        ),
        "review_status": _enum(
            item["review_status"], CLASSIFICATION_REVIEW_STATES, "%s.review_status" % path
        ),
        "route": _enum(item["route"], CLASSIFICATION_ROUTES, "%s.route" % path),
        "evidence_obligations": _strings(
            item["evidence_obligations"], "%s.evidence_obligations" % path
        ),
        "lexical_evidence_ids": _strings(
            item["lexical_evidence_ids"], "%s.lexical_evidence_ids" % path
        ),
        "usage_evidence_ids": _strings(
            item["usage_evidence_ids"], "%s.usage_evidence_ids" % path
        ),
        "counterevidence_ids": _strings(
            item["counterevidence_ids"], "%s.counterevidence_ids" % path
        ),
        "lexical_independence_keys": _strings(
            item["lexical_independence_keys"], "%s.lexical_independence_keys" % path
        ),
        "usage_independence_keys": _strings(
            item["usage_independence_keys"], "%s.usage_independence_keys" % path
        ),
        "classification_basis": _strings(
            item["classification_basis"], "%s.classification_basis" % path
        ),
        "scientific_confidence_status": _text(
            item["scientific_confidence_status"], "%s.scientific_confidence_status" % path
        ),
        "claim_status": _text(item["claim_status"], "%s.claim_status" % path),
        "eligible_for_opportunity_revision": _boolean(
            item["eligible_for_opportunity_revision"], "%s.eligible_for_opportunity_revision" % path
        ),
        "eligible_for_card_drafting": _boolean(
            item["eligible_for_card_drafting"], "%s.eligible_for_card_drafting" % path
        ),
        "candidate_only": _boolean(item["candidate_only"], "%s.candidate_only" % path),
        "accepted_for_teaching": _boolean(
            item["accepted_for_teaching"], "%s.accepted_for_teaching" % path
        ),
        "publication_status": _text(
            item["publication_status"], "%s.publication_status" % path
        ),
        "publication_side_effect": _boolean(
            item["publication_side_effect"], "%s.publication_side_effect" % path
        ),
        "classification_sha256": _text(
            item["classification_sha256"], "%s.classification_sha256" % path, max_length=64
        ),
    }
    if (
        normalized["eligible_for_card_drafting"]
        or not normalized["candidate_only"]
        or normalized["accepted_for_teaching"]
        or normalized["publication_status"] != "not_published"
        or normalized["publication_side_effect"]
    ):
        _fail("authority", path, "classification cannot draft, accept, or publish")
    if normalized["mode"] == "synthetic_fixture":
        if (
            normalized["taxonomy_truth_status"] != "not_applicable_synthetic_fixture"
            or normalized["review_status"] != "not_applicable_synthetic_fixture"
            or normalized["route"] != "fixture_test_only"
            or normalized["eligible_for_opportunity_revision"]
        ):
            _fail("fixture_boundary", path, "fixture classifications have no production authority")
    if normalized["taxonomy_truth_status"] == "resource_gap" and normalized["target_realization"] != "resource_gap":
        _fail("resource_gap", path, "resource-gap truth requires resource-gap realization")
    if normalized["taxonomy_truth_status"] == "lexical_gap_hypothesis":
        if normalized["target_realization"] != "free_paraphrase":
            _fail("lexical_gap_gate", path, "requires free paraphrase")
        if normalized["evidence_obligations"]:
            _fail("lexical_gap_gate", path, "requires zero unresolved evidence obligations")
        if set(normalized["lexical_independence_keys"]).intersection(
            normalized["usage_independence_keys"]
        ):
            _fail("evidence_independence", path, "lexical and usage custody must be disjoint")
    expected_digest = normalized.pop("classification_sha256")
    actual_digest = _record_digest(
        "hapa.language.gap-realization-classification.v1", normalized
    )
    normalized["classification_sha256"] = expected_digest
    if expected_digest != actual_digest:
        _fail("classification_digest", "%s.classification_sha256" % path, "does not bind the result")
    return normalized


class GapDiscoveryEngine:
    """One bounded application core for graph, ensemble, filter, and classifier."""

    def __init__(self, index: OpportunityEvidenceIndex) -> None:
        self.index = index
        self.mode = index.mode

    def _family_row(
        self,
        family_id: str,
        signal_ids: Sequence[str],
        reason: str,
        *,
        metric_basis_points: Optional[int] = None,
        unavailable: bool = False,
    ) -> Dict[str, Any]:
        ids = sorted(set(signal_ids))
        if unavailable:
            status = "unavailable_resource_gap"
            ids = []
            metric_basis_points = None
        elif self.mode == "synthetic_fixture":
            status = "synthetic_fixture_signal" if ids else "synthetic_fixture_no_signal"
        else:
            status = "evaluated_signal" if ids else "evaluated_no_signal"
        return {
            "family_id": family_id,
            "status": status,
            "signal_ids": ids,
            "signal_count": len(ids),
            "metric_basis_points": metric_basis_points,
            "model_score": None,
            "reason": reason,
        }

    def _generator_families(
        self,
        candidate_id: str,
        source_sense_id: str,
        source_language: str,
        supporting: Sequence[Mapping[str, Any]],
        target_senses: Mapping[str, Mapping[str, Any]],
        usages: Mapping[str, Mapping[str, Any]],
    ) -> List[Dict[str, Any]]:
        missing_direct = [candidate_id] if not supporting else []
        asymmetric_edges: List[str] = []
        for edge in supporting:
            reverse = self.index.query_alignments(
                edge["target_sense_id"], source_language, limit=MAX_ALIGNMENTS_PER_CANDIDATE
            )
            reciprocal = any(
                item["support_kind"] == "target_realization"
                and item["target_sense_id"] == source_sense_id
                for item in reverse
            )
            if not reciprocal:
                asymmetric_edges.append(edge["alignment_id"])
        split_merge = [
            edge["alignment_id"]
            for edge in supporting
            if edge["relationship"] == "target_colexifies_senses"
        ]
        if len(target_senses) > 1:
            split_merge.extend(edge["alignment_id"] for edge in supporting)
        hypernyms = [
            edge["alignment_id"]
            for edge in supporting
            if edge["relationship"] in {"broader", "narrower"}
        ]
        mwe_paraphrase = [
            usage["usage_id"]
            for usage in usages.values()
            if usage["usage_branch"] in {"lexicalized_mwe", "free_paraphrase"}
        ]
        morphology = [
            usage["usage_id"]
            for usage in usages.values()
            if usage["usage_branch"] == "productive_morphology_or_grammar"
        ]

        alternative_counts: Dict[str, int] = {}
        total_occurrences = 0
        for usage in usages.values():
            frequency = usage["frequency_observation"]
            count = (
                int(frequency["occurrence_count"])
                if frequency["status"] == "observed_source_bounded"
                else 0
            )
            if count <= 0:
                continue
            alternative_counts[usage["sense_id"]] = (
                alternative_counts.get(usage["sense_id"], 0) + count
            )
            total_occurrences += count
        entropy_ids: List[str] = []
        entropy_metric = 0
        if len(alternative_counts) > 1 and total_occurrences:
            dominant = max(alternative_counts.values())
            dominant_share = (dominant * 10_000 + total_occurrences // 2) // total_occurrences
            entropy_metric = 10_000 - dominant_share
            entropy_ids = sorted(
                usage["usage_id"]
                for usage in usages.values()
                if usage["sense_id"] in alternative_counts
            )

        return [
            self._family_row(
                "direct_asymmetry",
                missing_direct,
                "direct target mapping absence is only an asymmetry signal, never lexical absence",
                metric_basis_points=10_000 if missing_direct else 0,
            ),
            self._family_row(
                "cycle_asymmetry",
                asymmetric_edges,
                "explicit reverse-sense cycles are checked directly without an English pivot",
                metric_basis_points=(
                    (len(asymmetric_edges) * 10_000 + len(supporting) // 2) // len(supporting)
                    if supporting
                    else 0
                ),
            ),
            self._family_row(
                "sense_split_merge_colexification",
                split_merge,
                "explicit sense split/merge and colexification relations only",
                metric_basis_points=min(10_000, max(0, len(target_senses) - 1) * 2_500),
            ),
            self._family_row(
                "hypernym_mismatch",
                hypernyms,
                "only explicit broader/narrower lexical relations contribute",
                metric_basis_points=10_000 if hypernyms else 0,
            ),
            self._family_row(
                "mwe_paraphrase_compression",
                mwe_paraphrase,
                "explicit lexicalized-MWE or free-paraphrase usage branches only",
                metric_basis_points=10_000 if mwe_paraphrase else 0,
            ),
            self._family_row(
                "morphology_syntax",
                morphology,
                "explicit productive morphology or syntax evidence only",
                metric_basis_points=10_000 if morphology else 0,
            ),
            self._family_row(
                "translation_entropy",
                entropy_ids,
                "deterministic integer alternative-dispersion proxy; not cross-corpus Shannon entropy",
                metric_basis_points=entropy_metric,
            ),
            self._family_row(
                "local_embedding_csls_stability",
                (),
                "no local embedding model/index or CSLS stability run is available",
                unavailable=True,
            ),
        ]

    def discover_pair(self, source_sense_id: str, target_language: str) -> Dict[str, Any]:
        source_sense = self.index.get_sense(source_sense_id)
        if source_sense is None:
            _fail("sense_reference", "$.source_sense_id", "is not indexed")
        target = _language(target_language, "$.target_language")
        source = source_sense["language"]
        if source == target:
            _fail("directed_pair", "$", "source and target languages must differ")
        if self.mode == "production":
            assert self.index.source_catalog is not None
            readiness = build_production_readiness_report(self.index.source_catalog)
            row = next(
                item
                for item in readiness["directions"]
                if item["source_language"] == source and item["target_language"] == target
            )
            if row["status"] == "resource_gap":
                _fail("resource_gap", "$", "production lexical/usage sources are unavailable")

        alignments = self.index.query_alignments(
            source_sense_id, target, limit=MAX_ALIGNMENTS_PER_CANDIDATE
        )
        supporting = [edge for edge in alignments if edge["support_kind"] == "target_realization"]
        counter = [edge for edge in alignments if edge["support_kind"] == "counterevidence"]
        target_senses: Dict[str, Dict[str, Any]] = {}
        usages: Dict[str, Dict[str, Any]] = {}
        truncated = len(alignments) >= MAX_ALIGNMENTS_PER_CANDIDATE
        for edge in supporting:
            sense = self.index.get_sense(edge["target_sense_id"])
            if sense is not None:
                target_senses[sense["sense_id"]] = sense
        for sense_id in sorted(target_senses):
            rows = self.index.query_usage(
                sense_id, limit=MAX_USAGE_PER_TARGET_SENSE
            )
            if len(rows) >= MAX_USAGE_PER_TARGET_SENSE:
                truncated = True
            for usage in rows:
                if len(usages) >= MAX_USAGE_PER_CANDIDATE:
                    truncated = True
                    break
                usages[usage["usage_id"]] = usage

        lexical_keys = sorted(
            {edge["source_binding"]["independence_key"] for edge in supporting}
        )
        usage_keys = sorted(
            {usage["source_binding"]["independence_key"] for usage in usages.values()}
        )
        obligations: List[str] = []
        if not supporting:
            obligations.append("independent_target_lexical_mapping_required")
        if supporting and not usages:
            obligations.append("independent_target_usage_corroboration_required")
        if set(lexical_keys).intersection(usage_keys):
            obligations.append("independent_evidence_custody_required")
        frequency_count = sum(
            usage["frequency_observation"]["status"] == "observed_source_bounded"
            for usage in usages.values()
        )
        dispersion_count = sum(
            usage["dispersion_observation"]["status"] == "observed_source_bounded"
            for usage in usages.values()
        )
        if usages and frequency_count != len(usages):
            obligations.append("usage_frequency_observation_required")
        if usages and dispersion_count != len(usages):
            obligations.append("usage_dispersion_observation_required")
        if counter:
            obligations.append("counterevidence_adjudication_required")
        if truncated:
            obligations.append("bounded_query_followup_required")
        if not supporting:
            evidence_status = "mapping_gap_candidate"
        elif not usages or set(lexical_keys).intersection(usage_keys):
            evidence_status = "resource_gap"
        else:
            evidence_status = "evidence_candidate"
        source_identity = {
            "lexical_sense_id": source_sense["sense_id"],
            "version": source_sense["sense_version"],
            "language": source,
            "part_of_speech": source_sense["part_of_speech"],
        }
        candidate_id = make_opportunity_id(
            source, target, source_identity, source_sense["scope_id"]
        )
        generator_families = self._generator_families(
            candidate_id,
            source_sense["sense_id"],
            source,
            supporting,
            target_senses,
            usages,
        )
        explicit_variant_count = len(
            source_sense["lemma_adapter"]["explicit_variants"]
        ) + sum(
            len(sense["lemma_adapter"]["explicit_variants"])
            for sense in target_senses.values()
        )
        candidate: Dict[str, Any] = {
            "schema_version": GAP_CANDIDATE_SCHEMA,
            "candidate_id": candidate_id,
            "mode": self.mode,
            "source_language": source,
            "target_language": target,
            "source_sense_id": source_sense["sense_id"],
            "source_sense_version": source_sense["sense_version"],
            "source_part_of_speech": source_sense["part_of_speech"],
            "scope_id": source_sense["scope_id"],
            "target_sense_ids": sorted(target_senses),
            "lexical_alignment_ids": sorted(edge["alignment_id"] for edge in supporting),
            "usage_evidence_ids": sorted(usages),
            "counterevidence_ids": sorted(edge["alignment_id"] for edge in counter),
            "lexical_independence_keys": lexical_keys,
            "usage_independence_keys": usage_keys,
            "usage_branches": sorted({usage["usage_branch"] for usage in usages.values()}),
            "alignment_relationships": sorted({edge["relationship"] for edge in supporting}),
            "signal_counts": {
                "supporting_alignment_count": len(supporting),
                "target_sense_count": len(target_senses),
                "usage_evidence_count": len(usages),
                "counterevidence_count": len(counter),
                "lexical_independence_count": len(lexical_keys),
                "usage_independence_count": len(usage_keys),
                "frequency_observation_count": frequency_count,
                "dispersion_observation_count": dispersion_count,
                "explicit_variant_count": explicit_variant_count,
                "generator_signal_count": sum(
                    family["signal_count"]
                    for family in generator_families
                    if family["status"]
                    in {"evaluated_signal", "synthetic_fixture_signal"}
                ),
                "unavailable_generator_count": sum(
                    family["status"] == "unavailable_resource_gap"
                    for family in generator_families
                ),
            },
            "ensemble_methods": [
                "artifact_entity_namespace_gate",
                "counterevidence_scan",
                "direct_sense_alignment",
                "target_usage_corroboration",
            ],
            "generator_families": generator_families,
            "evidence_status": evidence_status,
            "evidence_obligations": sorted(set(obligations)),
            "query_truncated": truncated,
            "claim_status": (
                "synthetic_fixture_not_linguistic_evidence"
                if self.mode == "synthetic_fixture"
                else "machine_candidate_requires_bilingual_review"
            ),
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
            "extensions": {},
        }
        candidate["candidate_sha256"] = _record_digest(
            "hapa.language.gap-candidate.v1", candidate
        )
        return validate_gap_candidate(candidate)

    @staticmethod
    def _append_reason(
        reasons: List[Dict[str, Any]],
        code: str,
        severity: str,
        record_ids: Sequence[str],
        detail: str,
    ) -> None:
        reason = {
            "code": code,
            "severity": severity,
            "record_ids": sorted(set(record_ids)),
            "detail": detail,
        }
        if reason not in reasons:
            reasons.append(reason)

    def filter_candidate(self, candidate: Mapping[str, Any]) -> Dict[str, Any]:
        selected = validate_gap_candidate(candidate)
        if selected["mode"] != self.mode:
            _fail("mode", "$.mode", "candidate belongs to another index mode")
        reasons: List[Dict[str, Any]] = []
        records: List[Tuple[str, Dict[str, Any], frozenset]] = []
        source_sense = self.index.get_sense(selected["source_sense_id"])
        if source_sense is None:
            self._append_reason(
                reasons,
                "missing_source_sense",
                "blocking",
                [selected["source_sense_id"]],
                "candidate source sense is no longer present in the supplied index",
            )
        else:
            records.append(("sense", source_sense, _SENSE_ENTITY_KINDS))
        target_senses: Dict[str, Dict[str, Any]] = {}
        for sense_id in selected["target_sense_ids"]:
            sense = self.index.get_sense(sense_id)
            if sense is None:
                self._append_reason(
                    reasons,
                    "missing_target_sense",
                    "blocking",
                    [sense_id],
                    "aligned target sense is unavailable",
                )
            else:
                target_senses[sense_id] = sense
                records.append(("sense", sense, _SENSE_ENTITY_KINDS))
        usages: List[Dict[str, Any]] = []
        for usage_id in selected["usage_evidence_ids"]:
            usage = self.index.get_usage(usage_id)
            if usage is None:
                self._append_reason(
                    reasons,
                    "missing_usage_record",
                    "blocking",
                    [usage_id],
                    "usage corroboration is unavailable",
                )
            else:
                usages.append(usage)
                records.append(("usage", usage, _USAGE_ENTITY_KINDS))
        alignments: List[Dict[str, Any]] = []
        for alignment_id in selected["lexical_alignment_ids"] + selected["counterevidence_ids"]:
            edge = self.index.get_alignment(alignment_id)
            if edge is None:
                self._append_reason(
                    reasons,
                    "missing_alignment_record",
                    "blocking",
                    [alignment_id],
                    "alignment evidence is unavailable",
                )
            else:
                alignments.append(edge)
                records.append(("alignment", edge, _ALIGNMENT_ENTITY_KINDS))

        if selected["evidence_status"] == "resource_gap":
            self._append_reason(
                reasons,
                "candidate_resource_gap",
                "blocking",
                [selected["candidate_id"]],
                "candidate lacks independently usable lexical or usage evidence",
            )
        if not selected["lexical_alignment_ids"]:
            self._append_reason(
                reasons,
                "no_target_lexical_mapping",
                "review",
                [selected["candidate_id"]],
                "missing mapping remains no-evidence, not lexical absence",
            )
        if selected["lexical_alignment_ids"] and not selected["usage_evidence_ids"]:
            self._append_reason(
                reasons,
                "no_independent_usage_corroboration",
                "blocking",
                selected["lexical_alignment_ids"],
                "a lexical mapping alone cannot support a realization classification",
            )
        shared_keys = sorted(
            set(selected["lexical_independence_keys"]).intersection(
                selected["usage_independence_keys"]
            )
        )
        if shared_keys:
            self._append_reason(
                reasons,
                "evidence_channels_not_independent",
                "blocking",
                shared_keys,
                "lexical and usage corroboration share source custody",
            )
        if selected["counterevidence_ids"]:
            self._append_reason(
                reasons,
                "unadjudicated_counterevidence",
                "blocking",
                selected["counterevidence_ids"],
                "counterevidence must remain visible and receive attributed adjudication",
            )
        if selected["query_truncated"]:
            self._append_reason(
                reasons,
                "bounded_query_truncated",
                "blocking",
                [selected["candidate_id"]],
                "classification cannot ignore evidence outside the bounded query",
            )

        for record_kind, record, allowed_kinds in records:
            profile = record["entity_profile"]
            record_id = (
                record.get("sense_id") or record.get("usage_id") or record.get("alignment_id")
            )
            entity_kind = profile["entity_kind"]
            if entity_kind in _EXCLUDED_ENTITY_KINDS or entity_kind not in allowed_kinds:
                self._append_reason(
                    reasons,
                    "excluded_entity_kind",
                    "blocking",
                    [record_id],
                    "%s record is an entity/namespace artifact rather than eligible expression evidence" % record_kind,
                )
            if profile["namespace_status"] not in {"verified_main", "not_applicable"}:
                self._append_reason(
                    reasons,
                    "ineligible_namespace",
                    "blocking",
                    [record_id],
                    "unknown or non-main namespace evidence is quarantined",
                )
            if profile["artifact_flags"]:
                self._append_reason(
                    reasons,
                    "artifact_flagged",
                    "blocking",
                    [record_id],
                    "artifact flags: %s" % ", ".join(profile["artifact_flags"]),
                )

        if source_sense is not None:
            for sense in [source_sense] + list(target_senses.values()):
                variants = sense["lemma_adapter"]["explicit_variants"]
                if any(
                    variant.get("inferred") is not False
                    or variant.get("authority")
                    != "caller_supplied_explicit_evidence"
                    for variant in variants
                ):
                    self._append_reason(
                        reasons,
                        "variant_inference_forbidden",
                        "blocking",
                        [sense["sense_id"]],
                        "variants must remain exact source-linked observations",
                    )
                elif variants:
                    self._append_reason(
                        reasons,
                        "explicit_variant_scope_review_required",
                        "review",
                        [sense["sense_id"]]
                        + [variant["evidence_id"] for variant in variants],
                        "explicit variants remain separate and require scope review",
                    )
            if source_sense["register_scope"] == "unspecified":
                self._append_reason(
                    reasons,
                    "source_register_scope_missing",
                    "review",
                    [source_sense["sense_id"]],
                    "register remains explicit evidence debt",
                )
            for target_sense in target_senses.values():
                if target_sense["register_scope"] == "unspecified":
                    self._append_reason(
                        reasons,
                        "target_register_scope_missing",
                        "review",
                        [target_sense["sense_id"]],
                        "target register remains explicit evidence debt",
                    )
                elif (
                    source_sense["register_scope"] != "unspecified"
                    and target_sense["register_scope"] != source_sense["register_scope"]
                ):
                    self._append_reason(
                        reasons,
                        "register_scope_mismatch",
                        "review",
                        [source_sense["sense_id"], target_sense["sense_id"]],
                        "register mismatch must remain a scoped residual",
                    )
                for field, code in (
                    ("region_scope", "target_region_scope_missing"),
                    ("community_scope", "target_community_scope_missing"),
                ):
                    if target_sense[field] == "unspecified":
                        self._append_reason(
                            reasons,
                            code,
                            "review",
                            [target_sense["sense_id"]],
                            "%s remains explicit evidence debt" % field,
                        )

        for usage in usages:
            target_sense = target_senses.get(usage["sense_id"])
            if target_sense is None:
                continue
            branch = usage["usage_branch"]
            if branch == "lexicalized_mwe" and target_sense["multiword_status"] != "lexicalized_mwe":
                self._append_reason(
                    reasons,
                    "mwe_analysis_missing",
                    "blocking",
                    [usage["usage_id"], target_sense["sense_id"]],
                    "multiword classification requires explicit lexicalization evidence",
                )
            if (
                branch == "productive_morphology_or_grammar"
                and target_sense["morphology_status"] != "explicit_source_analysis"
            ):
                self._append_reason(
                    reasons,
                    "morphology_analysis_missing",
                    "blocking",
                    [usage["usage_id"], target_sense["sense_id"]],
                    "productive morphology/grammar requires explicit source analysis",
                )
            if (
                branch == "culture_referential_lacuna"
                and target_sense["culture_scope"] == "not_applicable"
            ):
                self._append_reason(
                    reasons,
                    "culture_scope_missing",
                    "blocking",
                    [usage["usage_id"], target_sense["sense_id"]],
                    "culture-referential classification requires an explicit cultural scope",
                )
            elif branch == "culture_referential_lacuna":
                self._append_reason(
                    reasons,
                    "community_scope_review_required",
                    "review",
                    [usage["usage_id"], target_sense["sense_id"]],
                    "culture-referential candidates require attributed community review",
                )
            if usage["register_scope"] == "unspecified":
                self._append_reason(
                    reasons,
                    "usage_register_scope_missing",
                    "review",
                    [usage["usage_id"]],
                    "usage register remains explicit evidence debt",
                )
            if usage["frequency_observation"]["status"] != "observed_source_bounded":
                self._append_reason(
                    reasons,
                    "usage_frequency_observation_required",
                    "review",
                    [usage["usage_id"]],
                    "raw source-bounded frequency counts are unavailable",
                )
            if usage["dispersion_observation"]["status"] != "observed_source_bounded":
                self._append_reason(
                    reasons,
                    "usage_dispersion_observation_required",
                    "review",
                    [usage["usage_id"]],
                    "raw source-bounded dispersion counts are unavailable",
                )

        reasons.sort(key=lambda reason: (reason["severity"], reason["code"], reason["record_ids"]))
        blocking = any(reason["severity"] == "blocking" for reason in reasons)
        decision = "blocked" if blocking else ("review_required" if reasons else "pass")
        checked = len(records)
        result: Dict[str, Any] = {
            "schema_version": GAP_FILTER_SCHEMA,
            "candidate_id": selected["candidate_id"],
            "mode": self.mode,
            "decision": decision,
            "reasons": reasons,
            "eligible_for_classification": not blocking,
            "eligible_for_card_drafting": False,
            "entity_records_checked": checked,
            "namespace_records_checked": checked,
            "artifact_records_checked": checked,
            "claim_status": (
                "synthetic_fixture_filter_only"
                if self.mode == "synthetic_fixture"
                else "candidate_filter_not_linguistic_truth"
            ),
            "accepted_for_teaching": False,
            "publication_side_effect": False,
        }
        result["filter_sha256"] = _record_digest(
            "hapa.language.gap-artifact-filter.v1", result
        )
        return validate_gap_filter_result(result)

    def classify_candidate(
        self,
        candidate: Mapping[str, Any],
        filter_result: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        selected = validate_gap_candidate(candidate)
        filtered = (
            self.filter_candidate(selected)
            if filter_result is None
            else validate_gap_filter_result(filter_result)
        )
        if selected["mode"] != self.mode or filtered["mode"] != self.mode:
            _fail("mode", "$", "candidate/filter belongs to another execution mode")
        if filtered["candidate_id"] != selected["candidate_id"]:
            _fail("candidate_identity", "$.filter_result", "belongs to another candidate")

        obligations = set(selected["evidence_obligations"])
        obligations.update(reason["code"] for reason in filtered["reasons"])
        basis: List[str] = []
        if not filtered["eligible_for_classification"]:
            realization = "resource_gap"
            basis.append("artifact_or_evidence_gate_blocked")
        else:
            relations = set(selected["alignment_relationships"])
            branches = set(selected["usage_branches"])
            mapped_relations = {
                _RELATIONSHIP_TO_REALIZATION[relation]
                for relation in relations
                if relation in _RELATIONSHIP_TO_REALIZATION
            }
            if "analogous" in relations:
                obligations.add("analogy_requires_adjudication")
            if not relations:
                realization = "no_evidence"
                obligations.add("independent_target_lexical_mapping_required")
                basis.append("no_target_alignment")
            elif len(mapped_relations) > 1 or (mapped_relations and "exact" in relations):
                realization = "no_evidence"
                obligations.add("conflicting_realization_evidence_requires_adjudication")
                basis.append("conflicting_alignment_relations")
            elif mapped_relations:
                realization = sorted(mapped_relations)[0]
                basis.append("explicit_semantic_alignment_relation")
            elif relations == {"exact"}:
                if len(branches) == 1:
                    realization = sorted(branches)[0]
                    basis.append("exact_alignment_plus_usage_branch")
                elif not branches:
                    realization = "resource_gap"
                    obligations.add("independent_target_usage_corroboration_required")
                    basis.append("target_usage_missing")
                else:
                    realization = "no_evidence"
                    obligations.add("conflicting_usage_branches_require_adjudication")
                    basis.append("conflicting_usage_branches")
            else:
                realization = "no_evidence"
                obligations.add("unsupported_alignment_relation_requires_review")
                basis.append("unsupported_or_analogous_alignment")

        if realization == "lexicalized_mwe":
            basis.append("explicit_lexicalized_multiword_branch")
        elif realization == "productive_morphology_or_grammar":
            basis.append("explicit_productive_morphology_or_grammar_branch")
        elif realization == "culture_referential_lacuna":
            basis.append("explicit_culture_referential_branch")
            obligations.add("community_scope_review_required")
        elif realization == "borrowing_or_transliteration":
            basis.append("explicit_borrowing_or_transliteration_branch")
        elif realization == "free_paraphrase":
            basis.append("explicit_free_paraphrase_branch")

        if self.mode == "synthetic_fixture":
            truth_status = "not_applicable_synthetic_fixture"
            review_status = "not_applicable_synthetic_fixture"
            route = "fixture_test_only"
            eligible_revision = False
            confidence = "uncalibrated_synthetic_fixture"
            claim_status = "mechanical_branch_only_not_linguistic_evidence"
        elif realization == "resource_gap":
            truth_status = "resource_gap"
            review_status = "evidence_pending"
            route = "data_repair"
            eligible_revision = True
            confidence = "resource_gap_no_scientific_claim"
            claim_status = "data_repair_only"
        elif realization == "free_paraphrase" and not obligations:
            truth_status = "lexical_gap_hypothesis"
            review_status = "bilingual_review_required"
            route = "opportunity_review"
            eligible_revision = True
            confidence = "uncalibrated_hypothesis_requires_bilingual_review"
            claim_status = "machine_hypothesis_not_reviewed_or_teaching_truth"
        else:
            truth_status = "mapping_gap_candidate"
            review_status = (
                "adjudication_required"
                if selected["counterevidence_ids"] or realization == "no_evidence"
                else "evidence_pending"
            )
            route = "opportunity_review"
            eligible_revision = True
            confidence = "uncalibrated_candidate_requires_bilingual_review"
            claim_status = "machine_candidate_not_reviewed_or_teaching_truth"
            obligations.add("bilingual_review_required")

        classification: Dict[str, Any] = {
            "schema_version": GAP_CLASSIFICATION_SCHEMA,
            "candidate_id": selected["candidate_id"],
            "mode": self.mode,
            "target_realization": realization,
            "taxonomy_truth_status": truth_status,
            "review_status": review_status,
            "route": route,
            "evidence_obligations": sorted(obligations),
            "lexical_evidence_ids": selected["lexical_alignment_ids"],
            "usage_evidence_ids": selected["usage_evidence_ids"],
            "counterevidence_ids": selected["counterevidence_ids"],
            "lexical_independence_keys": selected["lexical_independence_keys"],
            "usage_independence_keys": selected["usage_independence_keys"],
            "classification_basis": sorted(set(basis)),
            "scientific_confidence_status": confidence,
            "claim_status": claim_status,
            "eligible_for_opportunity_revision": eligible_revision,
            "eligible_for_card_drafting": False,
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
            "publication_side_effect": False,
        }
        classification["classification_sha256"] = _record_digest(
            "hapa.language.gap-realization-classification.v1", classification
        )
        return validate_gap_classification(classification)

    def discover_all_directions(
        self,
        *,
        max_source_senses_per_language: int = 50,
    ) -> Dict[str, Any]:
        limit = _integer(
            max_source_senses_per_language,
            "$.max_source_senses_per_language",
            minimum=1,
            maximum=MAX_SOURCE_SENSES_PER_LANGUAGE,
        )
        if self.mode == "production":
            assert self.index.source_catalog is not None
            readiness = build_production_readiness_report(self.index.source_catalog)
            run: Dict[str, Any] = {
                "schema_version": ENSEMBLE_RUN_SCHEMA,
                "mode": "production",
                "catalog_sha256": readiness["catalog_sha256"],
                "language_count": len(CORE_LANGUAGES),
                "direction_count": len(readiness["directions"]),
                "directions": copy.deepcopy(readiness["directions"]),
                "candidates": [],
                "candidate_count": 0,
                "resource_gap_direction_count": len(readiness["directions"]),
                "query_truncated": False,
                "network_used": False,
                "claim_status": "production_sources_unavailable_no_linguistic_claim",
                "candidate_only": True,
                "accepted_for_teaching": False,
                "publication_side_effect": False,
            }
        else:
            directions: List[Dict[str, Any]] = []
            candidates: Dict[str, Dict[str, Any]] = {}
            any_truncated = False
            for source_language, target_language in DIRECTED_LANGUAGE_PAIRS:
                senses = self.index.query_senses(
                    source_language, limit=min(limit + 1, MAX_SOURCE_SENSES_PER_LANGUAGE + 1)
                )
                truncated = len(senses) > limit
                any_truncated = any_truncated or truncated
                selected_senses = senses[:limit]
                direction_candidate_ids = []
                for sense in selected_senses:
                    candidate = self.discover_pair(sense["sense_id"], target_language)
                    candidates[candidate["candidate_id"]] = candidate
                    direction_candidate_ids.append(candidate["candidate_id"])
                directions.append(
                    {
                        "direction_id": "fixture:%s:%s" % (source_language, target_language),
                        "source_language": source_language,
                        "target_language": target_language,
                        "status": (
                            "synthetic_candidates"
                            if direction_candidate_ids
                            else "synthetic_no_source_senses"
                        ),
                        "candidate_ids": sorted(direction_candidate_ids),
                        "candidate_count": len(direction_candidate_ids),
                        "query_truncated": truncated,
                        "lexical_absence_claimed": False,
                        "inexpressibility_claimed": False,
                    }
                )
            run = {
                "schema_version": ENSEMBLE_RUN_SCHEMA,
                "mode": "synthetic_fixture",
                "catalog_sha256": None,
                "language_count": len(CORE_LANGUAGES),
                "direction_count": len(directions),
                "directions": directions,
                "candidates": [candidates[key] for key in sorted(candidates)],
                "candidate_count": len(candidates),
                "resource_gap_direction_count": 0,
                "query_truncated": any_truncated,
                "network_used": False,
                "claim_status": "synthetic_fixture_not_linguistic_evidence",
                "candidate_only": True,
                "accepted_for_teaching": False,
                "publication_side_effect": False,
            }
        run["run_sha256"] = _record_digest(
            "hapa.language.gap-candidate-ensemble.v1", run
        )
        return run


__all__ = [
    "CANDIDATE_EVIDENCE_STATES",
    "ENSEMBLE_RUN_SCHEMA",
    "FILTER_DECISIONS",
    "GAP_CANDIDATE_SCHEMA",
    "GAP_CLASSIFICATION_SCHEMA",
    "GAP_FILTER_SCHEMA",
    "GapDiscoveryEngine",
    "GapDiscoveryError",
    "validate_gap_candidate",
    "validate_gap_classification",
    "validate_gap_filter_result",
]
