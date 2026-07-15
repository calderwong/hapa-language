"""Plural, non-pivot meaning graph contract."""

import copy
from typing import Any, Dict, Set

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_string,
    require_unique_strings,
    validate_extensions,
    validate_external_mapping,
    validate_identity,
)

GRAPH_OBJECT_KINDS = frozenset(
    {
        "meaning_field", "concept_hypothesis", "contrast_set", "semantic_frame", "participant_role",
        "construal", "lexeme", "lexical_sense", "expression", "form", "script", "pronunciation",
        "prosody", "construction", "construction_slot", "communicative_act", "cultural_practice",
        "regional_variety", "register", "embodied_form", "contextual_embodied_use", "recorded_performance",
        "semantic_residual", "representation", "example", "misconception", "lesson", "lesson_variant",
        "prerequisite", "source", "evidence",
    }
)
REPRESENTATION_METHODS = frozenset({"nsm", "feature_bundle", "frame", "embedding", "example", "narrative", "other"})


def validate_meaning_graph(value: Any) -> Dict[str, Any]:
    graph = require_mapping(value, "$")
    allowed = {"identity", "objects", "links", "extensions"}
    require_fields(graph, allowed, "$")
    reject_unknown_fields(graph, allowed, "$")
    graph_identity = validate_identity(graph["identity"], "$.identity")
    if graph_identity["entity_kind"] != "meaning_graph":
        fail("entity_kind", "$.identity.entity_kind", "must be meaning_graph")

    objects = []
    ids: Set[str] = set()
    for index, raw in enumerate(require_list(graph["objects"], "$.objects")):
        path = f"$.objects[{index}]"
        item = require_mapping(raw, path)
        item_allowed = {"identity", "kind", "labels", "language", "scope", "representation_method", "external_mappings", "extensions"}
        require_fields(item, item_allowed, path)
        reject_unknown_fields(item, item_allowed, path)
        identity = validate_identity(item["identity"], f"{path}.identity")
        kind = require_string(item["kind"], f"{path}.kind")
        if kind not in GRAPH_OBJECT_KINDS or identity["entity_kind"] != kind:
            fail("graph_kind", f"{path}.kind", "must be a supported kind matching identity.entity_kind")
        if identity["global_id"] in ids:
            fail("duplicate_id", f"{path}.identity.global_id", "graph object identities must be independent")
        ids.add(identity["global_id"])
        labels = require_list(item["labels"], f"{path}.labels")
        for li, label in enumerate(labels):
            label_obj = require_mapping(label, f"{path}.labels[{li}]")
            require_fields(label_obj, {"language", "text"}, f"{path}.labels[{li}]")
            reject_unknown_fields(label_obj, {"language", "text"}, f"{path}.labels[{li}]", allow_extensions=False)
            require_string(label_obj["language"], f"{path}.labels[{li}].language")
            require_string(label_obj["text"], f"{path}.labels[{li}].text")
        method = item["representation_method"]
        if kind == "representation" and method not in REPRESENTATION_METHODS:
            fail("representation_method", f"{path}.representation_method", "must name a parallel representation method")
        if kind != "representation" and method is not None:
            fail("representation_method", f"{path}.representation_method", "is only valid on representation objects")
        mappings = [validate_external_mapping(m, f"{path}.external_mappings[{mi}]") for mi, m in enumerate(require_list(item["external_mappings"], f"{path}.external_mappings"))]
        objects.append({
            "identity": identity, "kind": kind, "labels": copy.deepcopy(labels),
            "language": item["language"], "scope": copy.deepcopy(dict(require_mapping(item["scope"], f"{path}.scope"))),
            "representation_method": method, "external_mappings": mappings,
            "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
        })
    if not objects:
        fail("min_items", "$.objects", "must contain independently addressable objects")

    links = []
    for index, raw in enumerate(require_list(graph["links"], "$.links")):
        path = f"$.links[{index}]"
        link = require_mapping(raw, path)
        allowed_link = {"identity", "from_id", "relation", "to_id", "residual_ids", "extensions"}
        require_fields(link, allowed_link, path)
        reject_unknown_fields(link, allowed_link, path)
        identity = validate_identity(link["identity"], f"{path}.identity")
        if identity["entity_kind"] != "meaning_link":
            fail("entity_kind", f"{path}.identity.entity_kind", "must be meaning_link")
        from_id = require_string(link["from_id"], f"{path}.from_id")
        to_id = require_string(link["to_id"], f"{path}.to_id")
        if from_id not in ids or to_id not in ids:
            fail("dangling_reference", path, "link endpoints must be graph object IDs")
        residual_ids = require_unique_strings(link["residual_ids"], f"{path}.residual_ids")
        if any(residual_id not in ids for residual_id in residual_ids):
            fail("dangling_reference", f"{path}.residual_ids", "residuals must be independently addressable graph objects")
        links.append({"identity": identity, "from_id": from_id, "relation": require_string(link["relation"], f"{path}.relation"), "to_id": to_id, "residual_ids": residual_ids, "extensions": validate_extensions(link["extensions"], f"{path}.extensions")})
    return {"identity": graph_identity, "objects": objects, "links": links, "extensions": validate_extensions(graph["extensions"])}
