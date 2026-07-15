"""Deterministic, private-by-default lesson planning and evidence transitions.

The lesson engine deliberately contains no storage, HTTP, CLI, locale, or clock
dependency.  Adapters provide timestamps and persist the returned projection.
Learner observations are constrained to small codes and bounded numeric values;
raw attempts, transcripts, audio, and video are outside this contract.
"""

from __future__ import annotations

import copy
import math
import re
import uuid
from typing import Any, Dict, List, Mapping, Sequence

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_list,
    require_mapping,
    require_number,
    require_string,
)


LESSON_DIMENSIONS = ("recognition", "production", "interpretation", "confidence")
LESSON_STAGE_IDS = (
    "scene_elicitation",
    "transfer_detection",
    "contrast_construal",
    "forms",
    "residual",
    "production",
    "teach_back",
    "contribution_invitation",
    "delayed_review_handoff",
)

_STAGE_WEIGHTS = (18, 10, 13, 13, 10, 16, 9, 6, 5)
_OUTCOMES = frozenset({"observed", "skipped", "needs_retry"})
_EVIDENCE_SOURCES = frozenset(
    {"learner_action", "self_report", "facilitator_observation", "delayed_recall"}
)
_CONTRIBUTION_INTENTS = frozenset({"declined", "considering", "draft_requested"})
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9._:-]{0,63}$")
_SAFE_LANGUAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,31}$")


_STAGE_DEFINITIONS: Sequence[Mapping[str, Any]] = (
    {
        "stage_id": "scene_elicitation",
        "presentation_key": "lesson.stage.scene_elicitation",
        "purpose_key": "establish_scene_before_pivot_language",
        "expected_dimensions": ("recognition", "interpretation", "confidence"),
        "content_roles": ("focal", "frame"),
    },
    {
        "stage_id": "transfer_detection",
        "presentation_key": "lesson.stage.transfer_detection",
        "purpose_key": "elicit_prior_model_and_mark_transfer_as_hypothesis",
        "expected_dimensions": ("interpretation", "confidence"),
        "content_roles": ("contrast", "residual"),
    },
    {
        "stage_id": "contrast_construal",
        "presentation_key": "lesson.stage.contrast_construal",
        "purpose_key": "reveal_contrast_space_and_construal",
        "expected_dimensions": ("recognition", "interpretation"),
        "content_roles": ("contrast", "construal"),
    },
    {
        "stage_id": "forms",
        "presentation_key": "lesson.stage.forms",
        "purpose_key": "connect_relevant_forms_constructions_and_embodiment",
        "expected_dimensions": ("recognition",),
        "content_roles": ("form", "construction"),
    },
    {
        "stage_id": "residual",
        "presentation_key": "lesson.stage.residual",
        "purpose_key": "preserve_shared_meaning_and_non_equivalence",
        "expected_dimensions": ("interpretation",),
        "content_roles": ("residual",),
    },
    {
        "stage_id": "production",
        "presentation_key": "lesson.stage.production",
        "purpose_key": "test_recognition_and_production_in_a_novel_context",
        "expected_dimensions": ("recognition", "production", "interpretation", "confidence"),
        "content_roles": ("focal", "construction", "form"),
    },
    {
        "stage_id": "teach_back",
        "presentation_key": "lesson.stage.teach_back",
        "purpose_key": "learner_explains_the_distinction_in_any_known_language",
        "expected_dimensions": ("production", "interpretation", "confidence"),
        "content_roles": ("contrast", "residual"),
    },
    {
        "stage_id": "contribution_invitation",
        "presentation_key": "lesson.stage.contribution_invitation",
        "purpose_key": "invite_a_separate_attributed_candidate_proposal",
        "expected_dimensions": (),
        "content_roles": (),
    },
    {
        "stage_id": "delayed_review_handoff",
        "presentation_key": "lesson.stage.delayed_review_handoff",
        "purpose_key": "schedule_delayed_recall_and_transfer_without_claiming_mastery",
        "expected_dimensions": (),
        "content_roles": (),
    },
)


def _stage_seconds(total_seconds: int) -> List[int]:
    """Allocate every second deterministically while preserving stage weights."""

    values = [(total_seconds * weight) // 100 for weight in _STAGE_WEIGHTS]
    remainder = total_seconds - sum(values)
    for index in range(remainder):
        values[index % len(values)] += 1
    return values


def _stage_content(card: Mapping[str, Any], stage_id: str) -> Dict[str, Any]:
    mechanics = card.get("mechanics", {})
    lesson = card.get("lesson", {})
    if stage_id == "scene_elicitation":
        return {"cue": copy.deepcopy(mechanics.get("cue"))}
    if stage_id == "transfer_detection":
        return {
            "misconception": copy.deepcopy(mechanics.get("misconception")),
            "hypothesis_status": "learner_model_hypothesis_not_fact",
        }
    if stage_id == "contrast_construal":
        return {"effect": copy.deepcopy(mechanics.get("effect"))}
    if stage_id == "forms":
        return {"guardrails": copy.deepcopy(mechanics.get("guardrails"))}
    if stage_id == "residual":
        return {"preserve_note": copy.deepcopy(mechanics.get("preserve_note"))}
    if stage_id == "production":
        return {
            "practice_protocol": copy.deepcopy(mechanics.get("practice_protocol")),
            "success_test": copy.deepcopy(mechanics.get("success_test")),
        }
    if stage_id == "teach_back":
        return {"intended_outcome": copy.deepcopy(card.get("intended_outcome"))}
    if stage_id == "contribution_invitation":
        return {
            "invitation": copy.deepcopy(lesson.get("contribution_invitation")),
            "publication_effect": "none_proposal_requires_separate_flow_and_review",
        }
    review = lesson.get("delayed_review", {})
    return {
        "after_days": copy.deepcopy(review.get("after_days", 2)),
        "source_dimensions": copy.deepcopy(review.get("dimensions", [])),
    }


def build_lesson_plan(card: Mapping[str, Any]) -> Dict[str, Any]:
    """Build the canonical scene-first plan from a validated Card manifest."""

    lesson = require_mapping(card.get("lesson"), "$.lesson")
    duration = lesson.get("duration_minutes")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 3 <= duration <= 10:
        fail("duration", "$.lesson.duration_minutes", "must be between three and ten minutes")
    source_sequence = [
        require_string(value, "$.lesson.sequence[%d]" % index)
        for index, value in enumerate(require_list(lesson.get("sequence"), "$.lesson.sequence"))
    ]
    require_string(
        lesson.get("contribution_invitation"), "$.lesson.contribution_invitation"
    )
    review = require_mapping(lesson.get("delayed_review"), "$.lesson.delayed_review")
    after_days = review.get("after_days")
    if (
        isinstance(after_days, bool)
        or not isinstance(after_days, int)
        or not 1 <= after_days <= 365
    ):
        fail("review_delay", "$.lesson.delayed_review.after_days", "must be an integer from 1 through 365")
    source_review_dimensions = [
        require_string(value, "$.lesson.delayed_review.dimensions[%d]" % index)
        for index, value in enumerate(
            require_list(review.get("dimensions"), "$.lesson.delayed_review.dimensions")
        )
    ]
    if len(source_review_dimensions) != len(set(source_review_dimensions)):
        fail("unique", "$.lesson.delayed_review.dimensions", "must not repeat dimensions")
    target_languages = [
        require_string(value, "$.languages[%d]" % index)
        for index, value in enumerate(require_list(card.get("languages"), "$.languages"))
    ]
    total_seconds = int(round(float(duration) * 60))
    seconds = _stage_seconds(total_seconds)
    graph_refs = require_mapping(card.get("graph_refs"), "$.graph_refs")
    stages: List[Dict[str, Any]] = []
    for index, definition in enumerate(_STAGE_DEFINITIONS):
        roles = definition["content_roles"]
        refs = {
            role: copy.deepcopy(graph_refs.get(role, []))
            for role in roles
            if graph_refs.get(role)
        }
        stages.append(
            {
                "stage_id": definition["stage_id"],
                "order": index + 1,
                "presentation_key": definition["presentation_key"],
                "purpose_key": definition["purpose_key"],
                "estimated_seconds": seconds[index],
                "expected_dimensions": list(definition["expected_dimensions"]),
                "content_refs": refs,
                "content": _stage_content(card, str(definition["stage_id"])),
                "input_policy": "any_known_language_or_nonverbal",
                "required_capabilities": [],
                "degraded_mode": "text_keyboard_or_nonverbal",
                "evidence_required_to_advance": False,
            }
        )
    return {
        "schema_version": "hapa.language.lesson-plan.v1",
        "duration_minutes": duration,
        "estimated_seconds": total_seconds,
        "sequence": list(LESSON_STAGE_IDS),
        "source_sequence": source_sequence,
        "stages": stages,
        "target_languages": target_languages,
        "pivot_language": None,
        "english_required": False,
        "response_language_policy": "any_known_language_or_nonverbal",
        "offline_capable": True,
        "camera_required": False,
        "microphone_required": False,
        "network_required": False,
        "dimensions": list(LESSON_DIMENSIONS),
        "dimension_aliases": {"conceptual_interpretation": "interpretation"},
        "review_policy": {
            "after_days": after_days,
            "dimensions": list(LESSON_DIMENSIONS),
            "source_dimensions": source_review_dimensions,
        },
        "truth_state": "candidate_not_accepted_for_teaching",
        "pedagogy_status": "unvalidated_candidate_lesson",
        "evidence_boundary": "fixture_behavior_not_learning_effectiveness",
    }


def initial_dimension_state() -> Dict[str, Dict[str, Any]]:
    return {
        dimension: {
            "status": "unobserved",
            "observations": 0,
            "latest_value": None,
            "latest_evidence_strength": None,
            "latest_source": None,
            "latest_stage_id": None,
        }
        for dimension in LESSON_DIMENSIONS
    }


def _safe_codes(value: Any, path: str) -> List[str]:
    items = require_list(value, path)
    if len(items) > 20:
        fail("max_items", path, "must contain at most 20 codes")
    result: List[str] = []
    for index, raw in enumerate(items):
        code = require_string(raw, "%s[%d]" % (path, index))
        if not _SAFE_CODE.fullmatch(code):
            fail("safe_code", "%s[%d]" % (path, index), "must be a bounded lower-case code")
        if code in result:
            fail("unique", path, "must not repeat codes")
        result.append(code)
    return result


def _unit_number(value: Any, path: str) -> float:
    number = require_number(value, path)
    if not math.isfinite(number):
        fail("finite", path, "must be a finite number")
    return number


def normalize_lesson_observation(stage_id: str, value: Any = None) -> Dict[str, Any]:
    """Normalize one bounded observation without accepting raw learner content."""

    if stage_id not in LESSON_STAGE_IDS:
        fail("lesson_stage", "$.stage", "is not a canonical lesson stage")
    item = require_mapping({} if value is None else value, "$.observation")
    allowed = {
        "outcome",
        "dimensions",
        "form_errors",
        "concept_errors",
        "response_language",
        "contribution_intent",
    }
    reject_unknown_fields(item, allowed, "$.observation", allow_extensions=False)
    outcome = item.get("outcome", "skipped")
    if outcome not in _OUTCOMES:
        fail("lesson_outcome", "$.observation.outcome", "is unsupported")
    raw_dimensions = require_mapping(item.get("dimensions", {}), "$.observation.dimensions")
    unknown_dimensions = set(raw_dimensions) - set(LESSON_DIMENSIONS)
    if unknown_dimensions:
        fail(
            "lesson_dimension",
            "$.observation.dimensions",
            "unsupported dimensions: " + ", ".join(sorted(unknown_dimensions)),
        )
    dimensions: Dict[str, Dict[str, Any]] = {}
    for dimension in LESSON_DIMENSIONS:
        if dimension not in raw_dimensions:
            continue
        path = "$.observation.dimensions.%s" % dimension
        row = require_mapping(raw_dimensions[dimension], path)
        reject_unknown_fields(row, {"value", "evidence_strength", "source"}, path, allow_extensions=False)
        if set(row) != {"value", "evidence_strength", "source"}:
            fail("required", path, "value, evidence_strength, and source are required")
        source = require_string(row["source"], path + ".source")
        if source not in _EVIDENCE_SOURCES:
            fail("lesson_evidence_source", path + ".source", "is unsupported")
        dimensions[dimension] = {
            "value": _unit_number(row["value"], path + ".value"),
            "evidence_strength": _unit_number(
                row["evidence_strength"], path + ".evidence_strength"
            ),
            "source": source,
        }
    if outcome == "skipped" and dimensions:
        fail("lesson_observation", "$.observation.dimensions", "skipped stages cannot claim evidence")
    response_language = item.get("response_language")
    if response_language is not None:
        response_language = require_string(response_language, "$.observation.response_language")
        if not _SAFE_LANGUAGE.fullmatch(response_language):
            fail(
                "response_language",
                "$.observation.response_language",
                "must be a language tag or nonverbal code",
            )
    contribution_intent = item.get("contribution_intent")
    if contribution_intent is not None:
        if stage_id != "contribution_invitation":
            fail(
                "contribution_stage",
                "$.observation.contribution_intent",
                "is only valid during the contribution invitation",
            )
        if contribution_intent not in _CONTRIBUTION_INTENTS:
            fail(
                "contribution_intent",
                "$.observation.contribution_intent",
                "is unsupported",
            )
    form_errors = _safe_codes(item.get("form_errors", []), "$.observation.form_errors")
    concept_errors = _safe_codes(
        item.get("concept_errors", []), "$.observation.concept_errors"
    )
    if outcome == "skipped" and (
        form_errors
        or concept_errors
        or response_language is not None
        or contribution_intent is not None
    ):
        fail(
            "lesson_observation",
            "$.observation",
            "skipped stages cannot claim coded evidence or intent",
        )
    return {
        "outcome": outcome,
        "dimensions": dimensions,
        "form_errors": form_errors,
        "concept_errors": concept_errors,
        "response_language": response_language,
        "contribution_intent": contribution_intent,
    }


def _increment_codes(current: Mapping[str, Any], values: Sequence[str]) -> Dict[str, int]:
    result = {str(key): int(value) for key, value in current.items()}
    for code in values:
        result[code] = result.get(code, 0) + 1
    return dict(sorted(result.items()))


def advance_lesson_state(
    state: Mapping[str, Any], observation: Mapping[str, Any], observed_at: str
) -> Dict[str, Any]:
    """Append one stage trace and derive independent dimension summaries."""

    result = copy.deepcopy(dict(state))
    sequence = result.get("sequence")
    index = result.get("step_index")
    if sequence != list(LESSON_STAGE_IDS) or not isinstance(index, int) or isinstance(index, bool):
        fail("lesson_state", "$", "does not contain a canonical resumable sequence")
    if index < 0 or index >= len(LESSON_STAGE_IDS):
        fail("lesson_complete", "$.step_index", "has no remaining stage")
    stage_id = LESSON_STAGE_IDS[index]
    normalized = normalize_lesson_observation(stage_id, observation)
    timestamp = require_string(observed_at, "$.observed_at")
    lesson_id = require_string(result.get("lesson_id"), "$.lesson_id")
    trace = result.setdefault("stage_trace", [])
    if not isinstance(trace, list) or len(trace) != index:
        fail("lesson_trace", "$.stage_trace", "must remain append-only and aligned to the sequence")
    trace.append(
        {
            "trace_id": "urn:hapa:language:lesson-trace:"
            + str(uuid.uuid5(uuid.NAMESPACE_URL, "%s:%d:%s" % (lesson_id, index, stage_id))),
            "stage_id": stage_id,
            "stage_index": index,
            "observed_at": timestamp,
            "outcome": normalized["outcome"],
            "dimensions": copy.deepcopy(normalized["dimensions"]),
            "form_errors": list(normalized["form_errors"]),
            "concept_errors": list(normalized["concept_errors"]),
            "response_language": normalized["response_language"],
            "contribution_intent": normalized["contribution_intent"],
            "privacy_class": "private_learner",
            "export_class": "never",
        }
    )
    dimensions = result.setdefault("dimensions", initial_dimension_state())
    if set(dimensions) != set(LESSON_DIMENSIONS):
        fail("lesson_state", "$.dimensions", "must keep all four dimensions separate")
    for dimension, value in normalized["dimensions"].items():
        row = dimensions[dimension]
        row.update(
            {
                "status": "observed",
                "observations": int(row.get("observations", 0)) + 1,
                "latest_value": value["value"],
                "latest_evidence_strength": value["evidence_strength"],
                "latest_source": value["source"],
                "latest_stage_id": stage_id,
            }
        )
    errors = result.setdefault("error_summary", {"form": {}, "concept": {}})
    errors["form"] = _increment_codes(errors.get("form", {}), normalized["form_errors"])
    errors["concept"] = _increment_codes(
        errors.get("concept", {}), normalized["concept_errors"]
    )
    if normalized["contribution_intent"] is not None:
        result["contribution_intent"] = {
            "intent": normalized["contribution_intent"],
            "effect": "none_candidate_proposal_not_created",
        }
    result["step_index"] = index + 1
    result["current_stage_id"] = (
        LESSON_STAGE_IDS[index + 1] if index + 1 < len(LESSON_STAGE_IDS) else None
    )
    result["last_step_at"] = timestamp
    observed_dimensions = sum(
        row.get("status") == "observed" for row in dimensions.values()
    )
    ready = result["step_index"] == len(LESSON_STAGE_IDS)
    if ready:
        result["evidence_status"] = (
            "ready_with_all_dimensions_observed"
            if observed_dimensions == len(LESSON_DIMENSIONS)
            else "ready_with_evidence_gaps"
        )
    else:
        result["evidence_status"] = (
            "in_progress_with_evidence" if observed_dimensions else "in_progress_with_evidence_gaps"
        )
    return result


def completion_summary(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Describe completion evidence without converting observations into mastery."""

    if state.get("step_index") != len(LESSON_STAGE_IDS):
        fail("lesson_incomplete", "$.step_index", "all canonical stages must be traversed")
    dimensions = require_mapping(state.get("dimensions"), "$.dimensions")
    observed = [
        name
        for name in LESSON_DIMENSIONS
        if isinstance(dimensions.get(name), Mapping)
        and dimensions[name].get("status") == "observed"
    ]
    missing = [name for name in LESSON_DIMENSIONS if name not in observed]
    return {
        "completion_quality": (
            "completed_with_evidence" if not missing else "completed_with_evidence_gaps"
        ),
        "observed_dimensions": observed,
        "missing_dimensions": missing,
        "stages_traversed": len(LESSON_STAGE_IDS),
        "mastery_claimed": False,
        "truth_state": "private_observation_not_pedagogical_proof",
    }
