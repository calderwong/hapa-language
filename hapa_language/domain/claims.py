"""Scoped claims, evidence, plural validation, and curated dissent."""

import copy
from typing import Any, Dict

from ..contracts import fail, reject_unknown_fields, require_fields, require_list, require_mapping, require_number, require_string, require_unique_strings, validate_extensions, validate_identity

VALIDATION_FACETS = frozenset({"candidate", "machine_inferred", "community_attested", "expert_reviewed", "corpus_supported", "disputed", "deprecated", "accepted_for_teaching"})
SCOPE_FIELDS = {"languages", "regions", "communities", "age_groups", "registers", "interaction_contexts", "media", "time"}


def _scope(value: Any, path: str) -> Dict[str, Any]:
    scope = require_mapping(value, path)
    require_fields(scope, SCOPE_FIELDS, path)
    reject_unknown_fields(scope, SCOPE_FIELDS, path, allow_extensions=False)
    result = {key: require_unique_strings(scope[key], f"{path}.{key}") for key in SCOPE_FIELDS - {"time"}}
    result["time"] = copy.deepcopy(dict(require_mapping(scope["time"], f"{path}.time")))
    return result


def validate_claim(value: Any) -> Dict[str, Any]:
    claim = require_mapping(value, "$")
    allowed = {"identity", "subject_id", "relation", "object", "scope", "author", "evidence", "confidence", "validation_facets", "competes_with", "supersedes", "retracts", "origin_kind", "extensions"}
    require_fields(claim, allowed, "$")
    reject_unknown_fields(claim, allowed, "$")
    identity = validate_identity(claim["identity"], "$.identity")
    if identity["entity_kind"] != "claim":
        fail("entity_kind", "$.identity.entity_kind", "must be claim")
    author = require_mapping(claim["author"], "$.author")
    require_fields(author, {"actor_id", "roles"}, "$.author")
    actor_id = require_string(author["actor_id"], "$.author.actor_id")
    evidence = require_unique_strings(claim["evidence"], "$.evidence", allow_empty=False)
    confidence = require_mapping(claim["confidence"], "$.confidence")
    require_fields(confidence, {"value", "basis", "uncertainty"}, "$.confidence")
    facets = []
    for index, raw in enumerate(require_list(claim["validation_facets"], "$.validation_facets")):
        path = f"$.validation_facets[{index}]"
        facet = require_mapping(raw, path)
        fields = {"facet", "actor_id", "authority_role", "event_id", "evidence_ids", "scope"}
        require_fields(facet, fields, path)
        reject_unknown_fields(facet, fields, path, allow_extensions=False)
        name = require_string(facet["facet"], f"{path}.facet")
        if name not in VALIDATION_FACETS:
            fail("validation_facet", f"{path}.facet", "must be an independent documented facet")
        normalized = {"facet": name, "actor_id": require_string(facet["actor_id"], f"{path}.actor_id"), "authority_role": require_string(facet["authority_role"], f"{path}.authority_role"), "event_id": require_string(facet["event_id"], f"{path}.event_id"), "evidence_ids": require_unique_strings(facet["evidence_ids"], f"{path}.evidence_ids"), "scope": _scope(facet["scope"], f"{path}.scope")}
        if name == "accepted_for_teaching" and (normalized["authority_role"] != "teaching_curator" or normalized["actor_id"] == actor_id or claim["origin_kind"] in {"machine_proposal", "learner_proposal"}):
            fail("self_promotion", path, "acceptance requires an independent teaching curator and cannot originate on a proposal")
        facets.append(normalized)
    if not facets:
        fail("min_items", "$.validation_facets", "must explicitly retain at least one truth facet")
    links = {}
    for key in ("competes_with", "supersedes", "retracts"):
        links[key] = require_unique_strings(claim[key], f"$.{key}")
        if identity["global_id"] in links[key]:
            fail("self_reference", f"$.{key}", "a claim cannot relate to itself")
    return {"identity": identity, "subject_id": require_string(claim["subject_id"], "$.subject_id"), "relation": require_string(claim["relation"], "$.relation"), "object": copy.deepcopy(dict(require_mapping(claim["object"], "$.object"))), "scope": _scope(claim["scope"], "$.scope"), "author": {"actor_id": actor_id, "roles": require_unique_strings(author["roles"], "$.author.roles", allow_empty=False)}, "evidence": evidence, "confidence": {"value": require_number(confidence["value"], "$.confidence.value"), "basis": require_string(confidence["basis"], "$.confidence.basis"), "uncertainty": require_string(confidence["uncertainty"], "$.confidence.uncertainty")}, "validation_facets": facets, **links, "origin_kind": require_string(claim["origin_kind"], "$.origin_kind"), "extensions": validate_extensions(claim["extensions"])}


def validate_curated_view(value: Any) -> Dict[str, Any]:
    view = require_mapping(value, "$")
    fields = {"identity", "labels", "scope", "included_claim_ids", "dissent_claim_ids", "excluded_claims", "curator", "review_decision_id", "status", "extensions"}
    require_fields(view, fields, "$")
    reject_unknown_fields(view, fields, "$")
    identity = validate_identity(view["identity"], "$.identity")
    included = require_unique_strings(view["included_claim_ids"], "$.included_claim_ids")
    dissent = require_unique_strings(view["dissent_claim_ids"], "$.dissent_claim_ids")
    if set(dissent) - set(included):
        fail("dissent_hidden", "$.dissent_claim_ids", "dissent must remain included and visible")
    status = require_string(view["status"], "$.status")
    if status == "published" and not view["review_decision_id"]:
        fail("review_required", "$.review_decision_id", "published views require a review decision")
    return {"identity": identity, "labels": copy.deepcopy(require_list(view["labels"], "$.labels")), "scope": _scope(view["scope"], "$.scope"), "included_claim_ids": included, "dissent_claim_ids": dissent, "excluded_claims": copy.deepcopy(require_list(view["excluded_claims"], "$.excluded_claims")), "curator": copy.deepcopy(dict(require_mapping(view["curator"], "$.curator"))), "review_decision_id": view["review_decision_id"], "status": status, "extensions": validate_extensions(view["extensions"])}
