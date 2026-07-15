"""Portable pedagogical Card manifests with evidence-derived mechanics."""

import copy
from typing import Any, Dict

from ..contracts import fail, reject_unknown_fields, require_fields, require_list, require_mapping, require_number, require_string, require_unique_strings, validate_extensions, validate_identity

CARD_TYPES = frozenset({"concept", "contrast", "construction", "gesture", "sound_script", "pragmatic", "bridge", "bilingual_writer", "discovery"})
GRAPH_REF_ROLES = {"focal", "contrast", "frame", "construal", "construction", "form", "residual", "claim", "evidence", "source"}
QUALITY_DIMENSIONS = ("completeness", "evidence", "review", "reuse", "outcomes")


def derive_quality(observations: Any) -> Dict[str, Any]:
    rows = require_list(observations, "$.quality.observations")
    values = {name: 0.0 for name in QUALITY_DIMENSIONS}
    event_ids = {name: [] for name in QUALITY_DIMENSIONS}
    for index, raw in enumerate(rows):
        path = f"$.quality.observations[{index}]"
        row = require_mapping(raw, path)
        fields = {"dimension", "value", "event_ids", "reversible"}
        require_fields(row, fields, path)
        reject_unknown_fields(row, fields, path, allow_extensions=False)
        dimension = require_string(row["dimension"], f"{path}.dimension")
        if dimension not in values:
            fail("quality_dimension", f"{path}.dimension", "must be an evidence-derived quality dimension")
        ids = require_unique_strings(row["event_ids"], f"{path}.event_ids", allow_empty=False)
        if row["reversible"] is not True:
            fail("quality_reversible", f"{path}.reversible", "quality evidence must be reversible")
        values[dimension] = require_number(row["value"], f"{path}.value")
        event_ids[dimension] = ids
    score = round(sum(values.values()) / len(QUALITY_DIMENSIONS), 4)
    tier = "raw" if score < 0.25 else "grounded" if score < 0.5 else "tested" if score < 0.75 else "reviewed" if score < 0.9 else "field_evidenced"
    affixes = []
    for dimension, label in (("evidence", "sourced"), ("review", "independently_reviewed"), ("reuse", "reused"), ("outcomes", "outcome_observed")):
        if values[dimension] >= 0.6 and event_ids[dimension]:
            affixes.append(label)
    return {"method": "evidence-derived-v1", "score": score, "tier": tier, "earned_affixes": affixes, "dimensions": values}


def validate_card_manifest(value: Any) -> Dict[str, Any]:
    card = require_mapping(value, "$")
    fields = {"identity", "card_type", "labels", "intended_outcome", "languages", "scope", "graph_refs", "mechanics", "lesson", "validation_facets", "learner_data_policy", "availability", "sync", "quality", "extensions"}
    require_fields(card, fields, "$")
    reject_unknown_fields(card, fields, "$")
    identity = validate_identity(card["identity"], "$.identity")
    if identity["entity_kind"] != "card_manifest":
        fail("entity_kind", "$.identity.entity_kind", "must be card_manifest")
    card_type = require_string(card["card_type"], "$.card_type")
    if card_type not in CARD_TYPES:
        fail("card_type", "$.card_type", "must be one of the nine documented Card types")
    refs = require_mapping(card["graph_refs"], "$.graph_refs")
    require_fields(refs, GRAPH_REF_ROLES, "$.graph_refs")
    reject_unknown_fields(refs, GRAPH_REF_ROLES, "$.graph_refs", allow_extensions=False)
    graph_refs = {role: require_unique_strings(refs[role], f"$.graph_refs.{role}", allow_empty=role not in {"focal", "claim", "source"}) for role in GRAPH_REF_ROLES}
    mechanics = require_mapping(card["mechanics"], "$.mechanics")
    mechanic_fields = {"cue", "practice_protocol", "effect", "misconception", "guardrails", "preserve_note", "success_test"}
    require_fields(mechanics, mechanic_fields, "$.mechanics")
    reject_unknown_fields(mechanics, mechanic_fields, "$.mechanics", allow_extensions=False)
    success = require_mapping(mechanics["success_test"], "$.mechanics.success_test")
    require_fields(success, {"observable", "criterion"}, "$.mechanics.success_test")
    lesson = require_mapping(card["lesson"], "$.lesson")
    lesson_fields = {"duration_minutes", "sequence", "variants", "prerequisite_ids", "contribution_invitation", "delayed_review"}
    require_fields(lesson, lesson_fields, "$.lesson")
    duration = lesson["duration_minutes"]
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 3 <= duration <= 10:
        fail("duration", "$.lesson.duration_minutes", "must be between three and ten minutes")
    policy = require_mapping(card["learner_data_policy"], "$.learner_data_policy")
    require_fields(policy, {"default_privacy", "public_derivative_requires_consent", "raw_attempt_exportable"}, "$.learner_data_policy")
    if policy["default_privacy"] != "private_local" or policy["public_derivative_requires_consent"] is not True or policy["raw_attempt_exportable"] is not False:
        fail("privacy_boundary", "$.learner_data_policy", "must keep learner struggle private and require minimized consented derivatives")
    quality = require_mapping(card["quality"], "$.quality")
    require_fields(quality, {"observations", "derived"}, "$.quality")
    derived = derive_quality(quality["observations"])
    if quality["derived"] != derived:
        fail("decorative_quality", "$.quality.derived", "must equal the deterministic evidence-derived result")
    facets = require_unique_strings(card["validation_facets"], "$.validation_facets", allow_empty=False)
    if "candidate" not in facets:
        fail("candidate_required", "$.validation_facets", "prototype Cards must remain visibly candidate")
    return {"identity": identity, "card_type": card_type, "labels": copy.deepcopy(require_list(card["labels"], "$.labels")), "intended_outcome": require_string(card["intended_outcome"], "$.intended_outcome"), "languages": require_unique_strings(card["languages"], "$.languages", allow_empty=False), "scope": copy.deepcopy(dict(require_mapping(card["scope"], "$.scope"))), "graph_refs": graph_refs, "mechanics": copy.deepcopy(dict(mechanics)), "lesson": copy.deepcopy(dict(lesson)), "validation_facets": facets, "learner_data_policy": copy.deepcopy(dict(policy)), "availability": copy.deepcopy(dict(require_mapping(card["availability"], "$.availability"))), "sync": copy.deepcopy(dict(require_mapping(card["sync"], "$.sync"))), "quality": {"observations": copy.deepcopy(quality["observations"]), "derived": derived}, "extensions": validate_extensions(card["extensions"])}
