"""Construction slots and proposal-only parser result contracts."""

import copy
from typing import Any, Dict

from ..contracts import fail, reject_unknown_fields, require_fields, require_list, require_mapping, require_number, require_string, require_unique_strings, validate_extensions, validate_identity

FIXEDNESS = {"fixed", "constrained", "open", "not_applicable"}


def validate_construction(value: Any) -> Dict[str, Any]:
    item = require_mapping(value, "$")
    fields = {"identity", "construction_kind", "languages", "form", "meaning_refs", "fixedness", "slots", "extensions"}
    require_fields(item, fields, "$")
    reject_unknown_fields(item, fields, "$")
    identity = validate_identity(item["identity"], "$.identity")
    if identity["entity_kind"] != "construction":
        fail("entity_kind", "$.identity.entity_kind", "must be construction")
    kind = require_string(item["construction_kind"], "$.construction_kind")
    if kind not in {"fixed", "partially_schematic", "fully_schematic"}:
        fail("construction_kind", "$.construction_kind", "unsupported construction kind")
    fixedness = require_mapping(item["fixedness"], "$.fixedness")
    dimensions = {"lexical", "morphosyntactic", "semantic", "pragmatic", "prosodic"}
    require_fields(fixedness, dimensions, "$.fixedness")
    if any(fixedness[d] not in FIXEDNESS for d in dimensions):
        fail("fixedness", "$.fixedness", "dimensions must remain separate and use the supported values")
    slots = []
    slot_ids = set()
    for index, raw in enumerate(require_list(item["slots"], "$.slots")):
        path = f"$.slots[{index}]"
        slot = require_mapping(raw, path)
        slot_fields = {"identity", "position", "optional", "ordering_before", "ordering_after", "constraints", "extensions"}
        require_fields(slot, slot_fields, path)
        identity_slot = validate_identity(slot["identity"], f"{path}.identity")
        if identity_slot["entity_kind"] != "construction_slot" or identity_slot["global_id"] in slot_ids:
            fail("slot_identity", f"{path}.identity", "slots require independent unique identities")
        slot_ids.add(identity_slot["global_id"])
        constraints = require_mapping(slot["constraints"], f"{path}.constraints")
        constraint_fields = {"lexical_items", "semantic_types", "participant_roles", "morphology", "syntax", "registers", "prosody", "nested_construction_ids", "allows_recursion", "max_depth"}
        require_fields(constraints, constraint_fields, f"{path}.constraints")
        if constraints["allows_recursion"] is True and (not isinstance(constraints["max_depth"], int) or constraints["max_depth"] < 1):
            fail("recursion_bound", f"{path}.constraints.max_depth", "recursive slots require a positive explicit bound")
        slots.append(copy.deepcopy(dict(slot)))
    return {"identity": identity, "construction_kind": kind, "languages": require_unique_strings(item["languages"], "$.languages", allow_empty=False), "form": copy.deepcopy(dict(require_mapping(item["form"], "$.form"))), "meaning_refs": require_unique_strings(item["meaning_refs"], "$.meaning_refs", allow_empty=False), "fixedness": copy.deepcopy(dict(fixedness)), "slots": slots, "extensions": validate_extensions(item["extensions"])}


def validate_parse_result(value: Any) -> Dict[str, Any]:
    result = require_mapping(value, "$")
    fields = {"parser_id", "utterance", "language", "scope", "alternatives", "truth_effect", "canonical_knowledge_changed", "extensions"}
    require_fields(result, fields, "$")
    reject_unknown_fields(result, fields, "$")
    if result["truth_effect"] != "candidate_only" or result["canonical_knowledge_changed"] is not False:
        fail("parser_promotion", "$", "parser output may rank candidates but cannot change canonical knowledge")
    alternatives = []
    ranks = []
    for index, raw in enumerate(require_list(result["alternatives"], "$.alternatives")):
        path = f"$.alternatives[{index}]"
        alt = require_mapping(raw, path)
        fields_alt = {"construction_id", "rank", "score", "evidence_ids", "heuristic_id", "slot_bindings", "residuals"}
        require_fields(alt, fields_alt, path)
        rank = alt["rank"]
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            fail("rank", f"{path}.rank", "must be a positive integer")
        ranks.append(rank)
        require_number(alt["score"], f"{path}.score")
        require_unique_strings(alt["evidence_ids"], f"{path}.evidence_ids", allow_empty=False)
        require_string(alt["heuristic_id"], f"{path}.heuristic_id")
        alternatives.append(copy.deepcopy(dict(alt)))
    if ranks != list(range(1, len(ranks) + 1)):
        fail("rank", "$.alternatives", "ranks must be deterministic and contiguous")
    return {"parser_id": require_string(result["parser_id"], "$.parser_id"), "utterance": require_string(result["utterance"], "$.utterance"), "language": require_string(result["language"], "$.language"), "scope": copy.deepcopy(dict(require_mapping(result["scope"], "$.scope"))), "alternatives": alternatives, "truth_effect": "candidate_only", "canonical_knowledge_changed": False, "extensions": validate_extensions(result["extensions"])}
