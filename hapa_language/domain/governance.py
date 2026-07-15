"""Local-private, append-only governance over immutable target versions.

Governance records overlay claims and contribution proposals.  They never edit a
base Claim, Card, or contribution.  Authority on a review action is a declaration
for audit and routing; this module never upgrades that declaration to verified
community, cultural, expert, or teaching authority.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Dict, Mapping, Optional, Sequence, Set, Tuple
import uuid

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_string,
    require_unique_strings,
    validate_extensions,
)
from .claims import VALIDATION_FACETS, validate_claim


REVIEW_CASE_SCHEMA = "hapa.language.review-case.v1"
REVIEW_ACTION_SCHEMA = "hapa.language.review-action.v1"
CURATED_VIEW_SCHEMA = "hapa.language.curated-view.v1"
REVIEW_PRIVACY_CLASS = "local_private"
REVIEW_EXPORT_CLASS = "never"
DECLARED_AUTHORITY_STATUS = "declared_not_verified"
LOCAL_VIEW_AUTHORITY = "local_curated_projection_not_consensus"

REVIEW_ACTIONS = frozenset(
    {
        "attest",
        "challenge",
        "narrow",
        "defer",
        "deprecate",
        "retract",
        "accept_for_teaching",
    }
)
ATTESTATION_FACETS = frozenset(
    {"community_attested", "expert_reviewed", "corpus_supported"}
)
ACTION_FIXED_FACETS = {
    "challenge": "disputed",
    "deprecate": "deprecated",
    "accept_for_teaching": "accepted_for_teaching",
}
ATTESTATION_ROLE_BY_FACET = {
    "community_attested": "community_reviewer",
    "expert_reviewed": "domain_expert",
    "corpus_supported": "corpus_reviewer",
}
BLOCKING_ACTIONS = frozenset({"challenge", "defer", "deprecate"})
COMMITTED_TARGET_STATUSES = frozenset({"committed", "committed_candidate", "reviewed_candidate"})
REGISTERED_EVIDENCE_PREFIXES = (
    "evidence:",
    "source:",
    "rights:",
    "license:",
    "hapa://hapa.language/evidence/",
    "hapa://hapa.language/source/",
    "hapa://hapa.language/rights/",
    "hapa://hapa.language/license/",
)
TARGET_KINDS = frozenset({"claim", "contribution"})
SCOPE_LIST_FIELDS = (
    "languages",
    "regions",
    "communities",
    "age_groups",
    "registers",
    "interaction_contexts",
    "media",
)
SCOPE_FIELDS = frozenset(set(SCOPE_LIST_FIELDS) | {"time"})

TARGET_FIELDS = frozenset(
    {
        "kind",
        "target_id",
        "target_version",
        "card_id",
        "origin_actor_id",
        "snapshot_digest",
        "commit_status",
        "base_status",
        "base_scope",
        "base_validation_facets",
        "competing_claim_ids",
    }
)
AUTHORITY_FIELDS = frozenset(
    {"status", "review_domain", "scope"}
)
ACTOR_FIELDS = frozenset(
    {"actor_id", "declared_roles", "declared_authority", "conflict_disclosures"}
)
DISSENT_FIELDS = frozenset(
    {"statement", "competing_claim_ids"}
)
ACTION_COMMAND_FIELDS = frozenset(
    {
        "action",
        "actor",
        "scope",
        "facet",
        "reason",
        "evidence_ids",
        "needed_evidence",
        "dissent",
        "resolves_action_ids",
        "previous_action_id",
        "extensions",
    }
)
REVIEW_ACTION_FIELDS = frozenset(
    set(ACTION_COMMAND_FIELDS)
    | {
        "schema_version",
        "review_case_id",
        "action_id",
        "sequence",
        "idempotency_key",
        "operation_digest",
        "occurred_at",
    }
)
REVIEW_CASE_FIELDS = frozenset(
    {
        "schema_version",
        "review_case_id",
        "target",
        "opened_by",
        "opened_at",
        "privacy_class",
        "export_class",
        "actions",
        "extensions",
    }
)

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:/-]{1,512}$")
_SAFE_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UTC_TIMESTAMP = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})T(?P<time>\d{2}:\d{2}:\d{2})(?P<fraction>\.\d{1,6})?Z$"
)


def _exact(value: Any, fields: Set[str], path: str) -> Mapping[str, Any]:
    item = require_mapping(value, path)
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    return item


def _identifier(value: Any, path: str) -> str:
    result = require_string(value, path)
    if not _SAFE_IDENTIFIER.fullmatch(result):
        fail("identifier", path, "must use bounded safe identifier characters")
    return result


def _nullable_identifier(value: Any, path: str) -> Optional[str]:
    return None if value is None else _identifier(value, path)


def _identifier_list(
    value: Any,
    path: str,
    *,
    allow_empty: bool = True,
    max_items: int = 64,
    sort_result: bool = True,
) -> list:
    rows = require_list(value, path)
    if not allow_empty and not rows:
        fail("min_items", path, "must contain at least one identifier")
    if len(rows) > max_items:
        fail("max_items", path, "must contain at most %d identifiers" % max_items)
    result = [_identifier(row, "%s[%d]" % (path, index)) for index, row in enumerate(rows)]
    if len(result) != len(set(result)):
        fail("unique", path, "must not contain duplicate identifiers")
    return sorted(result) if sort_result else result


def _timestamp(value: Any, path: str) -> str:
    result = require_string(value, path)
    match = _UTC_TIMESTAMP.fullmatch(result)
    if match is None:
        fail("timestamp", path, "must be a canonical UTC RFC 3339 timestamp ending in Z")
    fraction = match.group("fraction")
    padded = "" if fraction is None else "." + fraction[1:].ljust(6, "0")
    try:
        parsed = datetime.fromisoformat(
            "%sT%s%s+00:00" % (match.group("date"), match.group("time"), padded)
        )
    except ValueError:
        fail("timestamp", path, "must contain a valid calendar date and time")
    parsed = parsed.astimezone(timezone.utc)
    rendered = parsed.strftime("%Y-%m-%dT%H:%M:%S")
    if parsed.microsecond:
        rendered += "." + ("%06d" % parsed.microsecond).rstrip("0")
    return rendered + "Z"


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        fail("canonical_json", "$", "must contain only finite JSON values: %s" % exc)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def target_snapshot_digest(value: Any) -> str:
    """Return a deterministic digest for an immutable target snapshot."""

    return _digest(value)


def review_case_id_for(target_kind: str, target_id: str, target_version: str) -> str:
    kind = require_string(target_kind, "$.target.kind")
    if kind not in TARGET_KINDS:
        fail("target_kind", "$.target.kind", "must be claim or contribution")
    identifier = _identifier(target_id, "$.target.target_id")
    version = _identifier(target_version, "$.target.target_version")
    name = "%s|%s|%s|%s" % (REVIEW_CASE_SCHEMA, kind, identifier, version)
    return "review-case:" + str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def review_action_id_for(review_case_id: str, idempotency_key: str) -> str:
    case_id = _identifier(review_case_id, "$.review_case_id")
    key = require_string(idempotency_key, "$.idempotency_key")
    if not _SAFE_IDEMPOTENCY_KEY.fullmatch(key):
        fail("idempotency_key", "$.idempotency_key", "must use 1 through 128 safe characters")
    return "review-action:" + str(
        uuid.uuid5(uuid.NAMESPACE_URL, "%s|%s|%s" % (REVIEW_ACTION_SCHEMA, case_id, key))
    )


def _scope(value: Any, path: str) -> Dict[str, Any]:
    item = _exact(value, SCOPE_FIELDS, path)
    result: Dict[str, Any] = {}
    for field in SCOPE_LIST_FIELDS:
        values = require_unique_strings(item[field], "%s.%s" % (path, field))
        if len(values) > 64:
            fail("max_items", "%s.%s" % (path, field), "must contain at most 64 values")
        result[field] = sorted(values)
    time_scope = require_mapping(item["time"], path + ".time")
    if len(time_scope) > 16:
        fail("max_properties", path + ".time", "must contain at most 16 time qualifiers")
    for key, raw in time_scope.items():
        if not isinstance(key, str) or not key or len(key) > 64:
            fail("time_key", path + ".time", "time qualifier names must be bounded strings")
        if not isinstance(raw, (str, int, float, bool)) and raw is not None:
            fail("time_value", "%s.time.%s" % (path, key), "must be a scalar JSON qualifier")
    result["time"] = copy.deepcopy(dict(time_scope))
    return result


def _scope_subset(child: Mapping[str, Any], parent: Mapping[str, Any]) -> bool:
    for field in SCOPE_LIST_FIELDS:
        child_values = set(child[field])
        parent_values = set(parent[field])
        if parent_values and (not child_values or not child_values.issubset(parent_values)):
            return False
    parent_time = parent["time"]
    child_time = child["time"]
    if parent_time and child_time != parent_time:
        return False
    return True


def _scope_strict_subset(child: Mapping[str, Any], parent: Mapping[str, Any]) -> bool:
    return _scope_subset(child, parent) and _canonical_json(child) != _canonical_json(parent)


def _scope_overlaps(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    for field in SCOPE_LIST_FIELDS:
        left_values = set(left[field])
        right_values = set(right[field])
        if left_values and right_values and left_values.isdisjoint(right_values):
            return False
    # Time qualifiers are retained verbatim.  Unless two equal-key scalar values
    # explicitly disagree, the safe projection is to treat the scopes as possibly
    # overlapping instead of inventing interval semantics.
    for key in {"as_of", "from", "to", "start", "end"} & set(left["time"]) & set(right["time"]):
        if left["time"][key] != right["time"][key]:
            return False
    return True


def _authority(value: Any, path: str) -> Dict[str, Any]:
    item = _exact(value, AUTHORITY_FIELDS, path)
    if item["status"] != DECLARED_AUTHORITY_STATUS:
        fail(
            "authority_status",
            path + ".status",
            "governance stores declarations and never marks authority verified",
        )
    return {
        "status": DECLARED_AUTHORITY_STATUS,
        "review_domain": require_string(item["review_domain"], path + ".review_domain"),
        "scope": _scope(item["scope"], path + ".scope"),
    }


def _actor(value: Any, path: str) -> Dict[str, Any]:
    item = _exact(value, ACTOR_FIELDS, path)
    roles = require_unique_strings(item["declared_roles"], path + ".declared_roles", allow_empty=False)
    conflicts = require_unique_strings(item["conflict_disclosures"], path + ".conflict_disclosures")
    return {
        "actor_id": _identifier(item["actor_id"], path + ".actor_id"),
        "declared_roles": sorted(roles),
        "declared_authority": _authority(item["declared_authority"], path + ".declared_authority"),
        "conflict_disclosures": sorted(conflicts),
    }


def _dissent(value: Any, path: str, *, challenge: bool) -> Dict[str, Any]:
    item = _exact(value, DISSENT_FIELDS, path)
    statement = item["statement"]
    if statement is not None:
        statement = require_string(statement, path + ".statement")
    competing = _identifier_list(item["competing_claim_ids"], path + ".competing_claim_ids")
    if challenge and statement is None:
        fail(
            "challenge_detail",
            path,
            "a challenge must state the disagreement",
        )
    if not challenge and (statement is not None or competing):
        fail("dissent_action", path, "dissent detail belongs on a challenge action")
    return {
        "statement": statement,
        "competing_claim_ids": competing,
    }


def _facet(value: Any, path: str, action: str) -> Optional[str]:
    if action == "attest":
        facet = require_string(value, path)
        if facet not in ATTESTATION_FACETS:
            fail("attestation_facet", path, "must name a community, expert, or corpus facet")
        return facet
    expected = ACTION_FIXED_FACETS.get(action)
    if value != expected:
        if expected is None:
            fail("action_facet", path, "%s does not create a validation facet" % action)
        fail("action_facet", path, "%s must create the %s facet" % (action, expected))
    return expected


def _base_facet(value: Any, path: str) -> Dict[str, Any]:
    fields = {"facet", "actor_id", "authority_role", "event_id", "evidence_ids", "scope"}
    item = _exact(value, fields, path)
    facet = require_string(item["facet"], path + ".facet")
    if facet not in VALIDATION_FACETS:
        fail("validation_facet", path + ".facet", "must use the documented plural taxonomy")
    return {
        "facet": facet,
        "actor_id": _identifier(item["actor_id"], path + ".actor_id"),
        "authority_role": require_string(item["authority_role"], path + ".authority_role"),
        "event_id": _identifier(item["event_id"], path + ".event_id"),
        "evidence_ids": _identifier_list(item["evidence_ids"], path + ".evidence_ids"),
        "scope": _scope(item["scope"], path + ".scope"),
    }


def _target(value: Any, path: str = "$.target") -> Dict[str, Any]:
    item = _exact(value, TARGET_FIELDS, path)
    kind = require_string(item["kind"], path + ".kind")
    if kind not in TARGET_KINDS:
        fail("target_kind", path + ".kind", "must be claim or contribution")
    digest = require_string(item["snapshot_digest"], path + ".snapshot_digest")
    if not _SHA256.fullmatch(digest):
        fail("snapshot_digest", path + ".snapshot_digest", "must be a lowercase SHA-256 digest")
    facets = [
        _base_facet(raw, "%s.base_validation_facets[%d]" % (path, index))
        for index, raw in enumerate(require_list(item["base_validation_facets"], path + ".base_validation_facets"))
    ]
    if kind == "claim" and not facets:
        fail("base_facets", path + ".base_validation_facets", "a claim case must retain its base facets")
    if kind == "contribution" and facets:
        fail("base_facets", path + ".base_validation_facets", "a proposal case starts without claim facets")
    competing = _identifier_list(item["competing_claim_ids"], path + ".competing_claim_ids")
    return {
        "kind": kind,
        "target_id": _identifier(item["target_id"], path + ".target_id"),
        "target_version": _identifier(item["target_version"], path + ".target_version"),
        "card_id": _identifier(item["card_id"], path + ".card_id"),
        "origin_actor_id": _identifier(item["origin_actor_id"], path + ".origin_actor_id"),
        "snapshot_digest": digest,
        "commit_status": require_string(item["commit_status"], path + ".commit_status"),
        "base_status": require_string(item["base_status"], path + ".base_status"),
        "base_scope": _scope(item["base_scope"], path + ".base_scope"),
        "base_validation_facets": facets,
        "competing_claim_ids": competing,
    }


def make_review_target(
    *,
    kind: str,
    target_id: str,
    target_version: str,
    card_id: str,
    origin_actor_id: str,
    target_snapshot: Mapping[str, Any],
    commit_status: str,
    base_status: str,
    base_scope: Mapping[str, Any],
    base_validation_facets: Sequence[Mapping[str, Any]],
    competing_claim_ids: Sequence[str],
) -> Dict[str, Any]:
    """Build the immutable target reference used by exactly one review case."""

    normalized_snapshot: Mapping[str, Any]
    if kind == "claim":
        normalized_snapshot = validate_claim(target_snapshot)
    else:
        normalized_snapshot = copy.deepcopy(dict(require_mapping(target_snapshot, "$.target_snapshot")))
    return _target(
        {
            "kind": kind,
            "target_id": target_id,
            "target_version": target_version,
            "card_id": card_id,
            "origin_actor_id": origin_actor_id,
            "snapshot_digest": target_snapshot_digest(normalized_snapshot),
            "commit_status": commit_status,
            "base_status": base_status,
            "base_scope": copy.deepcopy(base_scope),
            "base_validation_facets": copy.deepcopy(list(base_validation_facets)),
            "competing_claim_ids": list(competing_claim_ids),
        }
    )


def open_review_case(
    target: Mapping[str, Any], *, opened_by: str, opened_at: str, extensions: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    normalized_target = _target(target)
    case = {
        "schema_version": REVIEW_CASE_SCHEMA,
        "review_case_id": review_case_id_for(
            normalized_target["kind"],
            normalized_target["target_id"],
            normalized_target["target_version"],
        ),
        "target": normalized_target,
        "opened_by": _identifier(opened_by, "$.opened_by"),
        "opened_at": _timestamp(opened_at, "$.opened_at"),
        "privacy_class": REVIEW_PRIVACY_CLASS,
        "export_class": REVIEW_EXPORT_CLASS,
        "actions": [],
        "extensions": validate_extensions(dict(extensions or {}), "$.extensions"),
    }
    return validate_review_case(case)


def _command(value: Any, path: str = "$.command") -> Dict[str, Any]:
    item = _exact(value, ACTION_COMMAND_FIELDS, path)
    action = require_string(item["action"], path + ".action")
    if action not in REVIEW_ACTIONS:
        fail("review_action", path + ".action", "must use one of the seven governance actions")
    evidence_ids = _identifier_list(item["evidence_ids"], path + ".evidence_ids")
    for index, evidence_id in enumerate(evidence_ids):
        if not evidence_id.startswith(REGISTERED_EVIDENCE_PREFIXES):
            fail(
                "registered_evidence_reference",
                "%s.evidence_ids[%d]" % (path, index),
                "must use an evidence, source, rights, or license registry identifier",
            )
    return {
        "action": action,
        "actor": _actor(item["actor"], path + ".actor"),
        "scope": _scope(item["scope"], path + ".scope"),
        "facet": _facet(item["facet"], path + ".facet", action),
        "reason": require_string(item["reason"], path + ".reason"),
        "evidence_ids": evidence_ids,
        "needed_evidence": sorted(
            require_unique_strings(item["needed_evidence"], path + ".needed_evidence")
        ),
        "dissent": _dissent(item["dissent"], path + ".dissent", challenge=action == "challenge"),
        "resolves_action_ids": _identifier_list(
            item["resolves_action_ids"], path + ".resolves_action_ids"
        ),
        "previous_action_id": _nullable_identifier(item["previous_action_id"], path + ".previous_action_id"),
        "extensions": validate_extensions(item["extensions"], path + ".extensions"),
    }


def _persisted_action(value: Any, path: str) -> Dict[str, Any]:
    item = _exact(value, REVIEW_ACTION_FIELDS, path)
    if item["schema_version"] != REVIEW_ACTION_SCHEMA:
        fail("schema_version", path + ".schema_version", "must use the review-action schema")
    command = _command({key: item[key] for key in ACTION_COMMAND_FIELDS}, path)
    sequence = item["sequence"]
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        fail("sequence", path + ".sequence", "must be a positive integer")
    idempotency_key = require_string(item["idempotency_key"], path + ".idempotency_key")
    if not _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        fail("idempotency_key", path + ".idempotency_key", "must use 1 through 128 safe characters")
    operation_digest = require_string(item["operation_digest"], path + ".operation_digest")
    if operation_digest != _digest(command):
        fail("operation_digest", path + ".operation_digest", "does not match the canonical command")
    case_id = _identifier(item["review_case_id"], path + ".review_case_id")
    action_id = _identifier(item["action_id"], path + ".action_id")
    if action_id != review_action_id_for(case_id, idempotency_key):
        fail("action_id", path + ".action_id", "must derive from case and idempotency key")
    return {
        "schema_version": REVIEW_ACTION_SCHEMA,
        "review_case_id": case_id,
        "action_id": action_id,
        "sequence": sequence,
        "idempotency_key": idempotency_key,
        "operation_digest": operation_digest,
        "occurred_at": _timestamp(item["occurred_at"], path + ".occurred_at"),
        **command,
    }


def _check_action(
    action: Mapping[str, Any],
    *,
    target: Mapping[str, Any],
    expected_sequence: int,
    previous_action_id: Optional[str],
    current_scope: Mapping[str, Any],
    attesters: Set[str],
    positive_attestations: Sequence[Mapping[str, Any]],
    challengers: Set[str],
    resolvers: Set[str],
    unresolved: Dict[str, Dict[str, Any]],
    terminal: bool,
    path: str,
) -> Tuple[Dict[str, Any], bool]:
    if terminal:
        fail("terminal_review_case", path, "a retracted target cannot receive another action")
    if action["sequence"] != expected_sequence:
        fail("action_sequence", path + ".sequence", "must be contiguous and append-only")
    if action["previous_action_id"] != previous_action_id:
        fail("stale_review_case", path + ".previous_action_id", "must name the current action head")
    if not _scope_subset(action["scope"], current_scope):
        fail("review_scope", path + ".scope", "cannot broaden the current target scope")
    if not _scope_subset(action["scope"], action["actor"]["declared_authority"]["scope"]):
        fail("authority_scope", path + ".actor.declared_authority.scope", "must contain the full decision scope")

    action_name = action["action"]
    actor_id = action["actor"]["actor_id"]
    if actor_id == target["origin_actor_id"] and action_name != "retract":
        fail("origin_action_forbidden", path + ".actor.actor_id", "the originator may only retract this target")
    if action_name == "retract" and actor_id != target["origin_actor_id"]:
        fail("retraction_actor", path + ".actor.actor_id", "only the target originator may retract it")

    if action_name in {"attest", "challenge", "narrow", "deprecate", "accept_for_teaching"} and not action["evidence_ids"]:
        fail("registered_evidence_required", path + ".evidence_ids", "%s requires registered evidence references" % action_name)
    if action_name == "defer" and not action["needed_evidence"]:
        fail("needed_evidence", path + ".needed_evidence", "defer must state the evidence still needed")
    if action_name == "challenge":
        if not action["needed_evidence"]:
            fail("needed_evidence", path + ".needed_evidence", "challenge must state evidence that could resolve it")
        if not action["dissent"]["competing_claim_ids"]:
            fail("related_claim_required", path + ".dissent.competing_claim_ids", "challenge must reference a related claim")
    elif action["needed_evidence"] and action_name != "defer":
        fail("needed_evidence_action", path + ".needed_evidence", "needed evidence belongs on challenge or defer")
    if action_name != "narrow" and action["resolves_action_ids"]:
        fail("resolution_action", path + ".resolves_action_ids", "only a narrowing decision may resolve cited blockers")

    if action_name == "narrow":
        if not _scope_strict_subset(action["scope"], current_scope):
            fail("scope_not_narrower", path + ".scope", "must strictly narrow at least one scope facet")
        for resolved_id in action["resolves_action_ids"]:
            blocker = unresolved.get(resolved_id)
            if blocker is None or blocker["action"] not in BLOCKING_ACTIONS:
                fail("unknown_resolution", path + ".resolves_action_ids", "must cite an unresolved challenge, defer, or deprecation")
            if not _scope_overlaps(action["scope"], blocker["scope"]):
                fail("resolution_scope", path + ".scope", "must overlap every cited unresolved decision")
            if actor_id in {target["origin_actor_id"], blocker["actor_id"]}:
                fail("resolver_conflict", path + ".actor.actor_id", "originators and blocker authors cannot resolve that blocker")
            if actor_id in attesters and len(attesters) == 1:
                fail("resolver_conflict", path + ".actor.actor_id", "the sole positive attester cannot resolve a challenge")
        for resolved_id in action["resolves_action_ids"]:
            del unresolved[resolved_id]
        if action["resolves_action_ids"]:
            resolvers.add(actor_id)
        current_scope = action["scope"]

    if action_name == "attest":
        required_role = ATTESTATION_ROLE_BY_FACET[action["facet"]]
        if required_role not in action["actor"]["declared_roles"]:
            fail("attestation_role", path + ".actor.declared_roles", "%s requires the %s role" % (action["facet"], required_role))
        attesters.add(actor_id)
    elif action_name in BLOCKING_ACTIONS:
        unresolved[action["action_id"]] = {
            "action_id": action["action_id"],
            "action": action_name,
            "actor_id": actor_id,
            "scope": copy.deepcopy(action["scope"]),
            "sequence": action["sequence"],
        }
        if action_name == "challenge":
            challengers.add(actor_id)
    elif action_name == "retract":
        if _canonical_json(action["scope"]) != _canonical_json(current_scope):
            fail("retraction_scope", path + ".scope", "terminal retraction must cover the current target scope")
        terminal = True
    elif action_name == "accept_for_teaching":
        if target["kind"] != "claim":
            fail(
                "contribution_promotion_forbidden",
                path + ".action",
                "a contribution may become a reviewed candidate but never teaching knowledge directly",
            )
        if target["commit_status"] not in COMMITTED_TARGET_STATUSES:
            fail("uncommitted_claim", path, "teaching acceptance requires a committed claim target")
        if actor_id in attesters | challengers | resolvers:
            fail("settler_history_conflict", path + ".actor.actor_id", "attesters, challengers, and blocker resolvers cannot later settle teaching acceptance")
        if "teaching_curator" not in action["actor"]["declared_roles"]:
            fail("teaching_role", path + ".actor.declared_roles", "must declare the teaching_curator role")
        if not action["scope"]["languages"] or not action["scope"]["communities"]:
            fail("concrete_teaching_scope", path + ".scope", "teaching acceptance requires concrete language and community scope")
        rights_ids = [
            item
            for item in action["evidence_ids"]
            if item.startswith(("rights:", "license:", "hapa://hapa.language/rights/", "hapa://hapa.language/license/"))
        ]
        qualifying_ids = [item for item in action["evidence_ids"] if item not in rights_ids]
        if not rights_ids or not qualifying_ids:
            fail("teaching_evidence", path + ".evidence_ids", "requires both qualifying evidence and a rights/license marker")
        eligible_attesters = [
            row
            for row in positive_attestations
            if row["facet"] == "community_attested"
            and row["actor_id"] != actor_id
            and row["scope"]["communities"]
            and _scope_subset(action["scope"], row["scope"])
        ]
        if not eligible_attesters:
            fail(
                "community_attestation_required",
                path,
                "teaching acceptance needs a differently authored in-scope community attestation",
            )
        active_blockers = [
            row for row in unresolved.values() if _scope_overlaps(action["scope"], row["scope"])
        ]
        if active_blockers:
            fail(
                "unresolved_review_decision",
                path,
                "teaching acceptance cannot auto-resolve overlapping challenges, deferrals, or deprecations",
            )
    return copy.deepcopy(dict(current_scope)), terminal


def validate_review_case(value: Any) -> Dict[str, Any]:
    """Validate a complete append-only case in one linear pass."""

    item = _exact(value, REVIEW_CASE_FIELDS, "$")
    if item["schema_version"] != REVIEW_CASE_SCHEMA:
        fail("schema_version", "$.schema_version", "must use the review-case schema")
    target = _target(item["target"])
    expected_case_id = review_case_id_for(target["kind"], target["target_id"], target["target_version"])
    case_id = _identifier(item["review_case_id"], "$.review_case_id")
    if case_id != expected_case_id:
        fail("review_case_id", "$.review_case_id", "must derive from the exact immutable target version")
    if item["privacy_class"] != REVIEW_PRIVACY_CLASS or item["export_class"] != REVIEW_EXPORT_CLASS:
        fail("review_custody", "$", "review cases are local-private and never public-feed exports")

    actions = []
    seen_ids: Set[str] = set()
    seen_keys: Set[str] = set()
    current_scope = target["base_scope"]
    previous_action_id: Optional[str] = None
    attesters: Set[str] = set()
    positive_attestations = []
    challengers: Set[str] = set()
    resolvers: Set[str] = set()
    unresolved: Dict[str, Dict[str, Any]] = {}
    terminal = False
    for index, raw in enumerate(require_list(item["actions"], "$.actions")):
        path = "$.actions[%d]" % index
        action = _persisted_action(raw, path)
        if action["review_case_id"] != case_id:
            fail("review_case_link", path + ".review_case_id", "must reference its containing case")
        if action["action_id"] in seen_ids or action["idempotency_key"] in seen_keys:
            fail("duplicate_action", path, "action IDs and idempotency keys must be unique per case")
        current_scope, terminal = _check_action(
            action,
            target=target,
            expected_sequence=index + 1,
            previous_action_id=previous_action_id,
            current_scope=current_scope,
            attesters=attesters,
            positive_attestations=positive_attestations,
            challengers=challengers,
            resolvers=resolvers,
            unresolved=unresolved,
            terminal=terminal,
            path=path,
        )
        if action["action"] == "attest":
            positive_attestations.append(
                {
                    "actor_id": action["actor"]["actor_id"],
                    "facet": action["facet"],
                    "scope": action["scope"],
                }
            )
        seen_ids.add(action["action_id"])
        seen_keys.add(action["idempotency_key"])
        previous_action_id = action["action_id"]
        actions.append(action)

    return {
        "schema_version": REVIEW_CASE_SCHEMA,
        "review_case_id": case_id,
        "target": target,
        "opened_by": _identifier(item["opened_by"], "$.opened_by"),
        "opened_at": _timestamp(item["opened_at"], "$.opened_at"),
        "privacy_class": REVIEW_PRIVACY_CLASS,
        "export_class": REVIEW_EXPORT_CLASS,
        "actions": actions,
        "extensions": validate_extensions(item["extensions"], "$.extensions"),
    }


def append_review_action(
    review_case: Mapping[str, Any],
    command: Mapping[str, Any],
    *,
    idempotency_key: str,
    occurred_at: str,
) -> Dict[str, Any]:
    """Append exactly one action or replay its deterministic prior result."""

    normalized_case = validate_review_case(review_case)
    normalized_command = _command(command)
    key = require_string(idempotency_key, "$.idempotency_key")
    if not _SAFE_IDEMPOTENCY_KEY.fullmatch(key):
        fail("idempotency_key", "$.idempotency_key", "must use 1 through 128 safe characters")
    operation_digest = _digest(normalized_command)
    for action in normalized_case["actions"]:
        if action["idempotency_key"] != key:
            continue
        if action["operation_digest"] != operation_digest:
            fail("idempotency_conflict", "$.idempotency_key", "the key was already used for a different command")
        return {"review_case": normalized_case, "action": action, "idempotent": True}

    actions = normalized_case["actions"]
    expected_head = None if not actions else actions[-1]["action_id"]
    if normalized_command["previous_action_id"] != expected_head:
        fail("stale_review_case", "$.command.previous_action_id", "must name the current action head")
    action = {
        "schema_version": REVIEW_ACTION_SCHEMA,
        "review_case_id": normalized_case["review_case_id"],
        "action_id": review_action_id_for(normalized_case["review_case_id"], key),
        "sequence": len(actions) + 1,
        "idempotency_key": key,
        "operation_digest": operation_digest,
        "occurred_at": _timestamp(occurred_at, "$.occurred_at"),
        **normalized_command,
    }
    candidate = copy.deepcopy(normalized_case)
    candidate["actions"].append(action)
    validated = validate_review_case(candidate)
    return {"review_case": validated, "action": validated["actions"][-1], "idempotent": False}


def project_review_case(review_case: Mapping[str, Any]) -> Dict[str, Any]:
    """Fold a case once; complexity is O(base facets + actions + dissent links)."""

    case = validate_review_case(review_case)
    target = case["target"]
    effective_scope = copy.deepcopy(target["base_scope"])
    facets = copy.deepcopy(target["base_validation_facets"])
    dissent = []
    action_ids = []
    terminal = False
    terminal_action_id: Optional[str] = None
    unresolved: Dict[str, Dict[str, Any]] = {}
    resolved_by: Dict[str, str] = {}
    decisions_by_id: Dict[str, Dict[str, Any]] = {}
    teaching_acceptances = []
    actors: Dict[str, Dict[str, Any]] = {}

    for action in case["actions"]:
        action_ids.append(action["action_id"])
        actor_id = action["actor"]["actor_id"]
        actors.setdefault(actor_id, copy.deepcopy(action["actor"]))
        action_name = action["action"]
        if action["facet"] is not None:
            facets.append(
                {
                    "facet": action["facet"],
                    "actor_id": actor_id,
                    "authority_role": ",".join(action["actor"]["declared_roles"]),
                    "authority_status": DECLARED_AUTHORITY_STATUS,
                    "event_id": action["action_id"],
                    "evidence_ids": copy.deepcopy(action["evidence_ids"]),
                    "scope": copy.deepcopy(action["scope"]),
                }
            )
        if action_name == "challenge":
            dissent.append(
                {
                    "action_id": action["action_id"],
                    "actor_id": actor_id,
                    "authority_status": DECLARED_AUTHORITY_STATUS,
                    "scope": copy.deepcopy(action["scope"]),
                    **copy.deepcopy(action["dissent"]),
                    "needed_evidence": copy.deepcopy(action["needed_evidence"]),
                    "resolved_by_action_id": None,
                }
            )
        if action_name == "narrow":
            for resolved_id in action["resolves_action_ids"]:
                if resolved_id in unresolved:
                    del unresolved[resolved_id]
                resolved_by[resolved_id] = action["action_id"]
            effective_scope = copy.deepcopy(action["scope"])
        elif action_name in BLOCKING_ACTIONS:
            decision = {
                "action_id": action["action_id"],
                "action": action_name,
                "actor_id": actor_id,
                "scope": copy.deepcopy(action["scope"]),
                "reason": action["reason"],
                "needed_evidence": copy.deepcopy(action["needed_evidence"]),
                "sequence": action["sequence"],
            }
            unresolved[action["action_id"]] = decision
            decisions_by_id[action["action_id"]] = copy.deepcopy(decision)
        elif action_name == "retract":
            terminal = True
            terminal_action_id = action["action_id"]
        elif action_name == "accept_for_teaching":
            teaching_acceptances.append(
                {
                    "action_id": action["action_id"],
                    "scope": copy.deepcopy(action["scope"]),
                    "sequence": action["sequence"],
                }
            )

    for row in dissent:
        row["resolved_by_action_id"] = resolved_by.get(row["action_id"])
    unresolved_decisions = sorted(unresolved.values(), key=lambda row: row["sequence"])
    resolved_decisions = []
    for action_id, resolver_id in resolved_by.items():
        original = decisions_by_id[action_id]
        resolved_decisions.append(
            {
                **copy.deepcopy(original),
                "resolved_by_action_id": resolver_id,
            }
        )
    resolved_decisions.sort(key=lambda row: row["sequence"])

    teaching_scopes = []
    for acceptance in teaching_acceptances:
        suspended_by = sorted(
            row["action_id"]
            for row in unresolved_decisions
            if _scope_overlaps(acceptance["scope"], row["scope"])
        )
        if terminal_action_id is not None:
            suspended_by.append(terminal_action_id)
            suspended_by.sort()
        teaching_scopes.append(
            {
                "action_id": acceptance["action_id"],
                "scope": acceptance["scope"],
                "active": not terminal and not suspended_by,
                "suspended_by_action_ids": suspended_by,
            }
        )
    teaching_accepted = any(row["active"] for row in teaching_scopes)
    active_deprecations = [row for row in unresolved_decisions if row["action"] == "deprecate"]
    active_challenges = [row for row in unresolved_decisions if row["action"] == "challenge"]
    active_deferrals = [row for row in unresolved_decisions if row["action"] == "defer"]
    serving_excluded = terminal or bool(active_deprecations)
    if terminal:
        status = "retracted"
    elif teaching_acceptances and not teaching_accepted:
        status = "accepted_for_teaching_suspended"
    elif active_deprecations:
        status = "deprecated"
    elif teaching_accepted:
        status = "accepted_for_teaching"
    elif active_challenges:
        status = "disputed_candidate"
    elif active_deferrals:
        status = "deferred_candidate"
    elif case["actions"] and case["actions"][-1]["action"] == "narrow":
        status = "narrowed_candidate"
    elif any(action["action"] == "attest" for action in case["actions"]):
        status = "attested_candidate"
    else:
        status = target["base_status"]

    exclusions = [
        {
            "action_id": row["action_id"],
            "scope": copy.deepcopy(row["scope"]),
            "reason": row["reason"],
            "active": row["action_id"] in unresolved,
            "resolved_by_action_id": resolved_by.get(row["action_id"]),
        }
        for row in sorted(decisions_by_id.values(), key=lambda value: value["sequence"])
        if row["action"] == "deprecate"
    ]
    return {
        "review_case_id": case["review_case_id"],
        "target": copy.deepcopy(target),
        "status": status,
        "terminal": terminal,
        "teaching_accepted": teaching_accepted and not serving_excluded,
        "serving_excluded": serving_excluded,
        "effective_scope": effective_scope,
        "validation_facets": facets,
        "dissent": dissent,
        "unresolved_decisions": copy.deepcopy(unresolved_decisions),
        "resolved_decisions": resolved_decisions,
        "teaching_acceptance_scopes": teaching_scopes,
        "serving_exclusions": exclusions,
        "action_ids": action_ids,
        "actors": [actors[key] for key in sorted(actors)],
        "authority_status": DECLARED_AUTHORITY_STATUS,
        "privacy_class": REVIEW_PRIVACY_CLASS,
        "export_class": REVIEW_EXPORT_CLASS,
    }


def _view_actor(value: Any, path: str) -> Dict[str, Any]:
    actor = _actor(value, path)
    return actor


def _projection_facet(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    base_fields = {"facet", "actor_id", "authority_role", "event_id", "evidence_ids", "scope"}
    action_fields = set(base_fields) | {"authority_status"}
    if set(item) == base_fields:
        return _base_facet(item, path)
    normalized = _exact(item, action_fields, path)
    if normalized["authority_status"] != DECLARED_AUTHORITY_STATUS:
        fail("authority_status", path + ".authority_status", "review authority is declared, not verified")
    facet = require_string(normalized["facet"], path + ".facet")
    if facet not in VALIDATION_FACETS:
        fail("validation_facet", path + ".facet", "must use the documented plural taxonomy")
    return {
        "facet": facet,
        "actor_id": _identifier(normalized["actor_id"], path + ".actor_id"),
        "authority_role": require_string(normalized["authority_role"], path + ".authority_role"),
        "authority_status": DECLARED_AUTHORITY_STATUS,
        "event_id": _identifier(normalized["event_id"], path + ".event_id"),
        "evidence_ids": _identifier_list(normalized["evidence_ids"], path + ".evidence_ids"),
        "scope": _scope(normalized["scope"], path + ".scope"),
    }


def _projected_dissent(value: Any, path: str) -> Dict[str, Any]:
    fields = {
        "action_id",
        "actor_id",
        "authority_status",
        "scope",
        "statement",
        "competing_claim_ids",
        "needed_evidence",
        "resolved_by_action_id",
    }
    item = _exact(value, fields, path)
    if item["authority_status"] != DECLARED_AUTHORITY_STATUS:
        fail("authority_status", path + ".authority_status", "review authority is declared, not verified")
    statement = require_string(item["statement"], path + ".statement")
    needed = require_unique_strings(
        item["needed_evidence"], path + ".needed_evidence", allow_empty=False
    )
    return {
        "action_id": _identifier(item["action_id"], path + ".action_id"),
        "actor_id": _identifier(item["actor_id"], path + ".actor_id"),
        "authority_status": DECLARED_AUTHORITY_STATUS,
        "scope": _scope(item["scope"], path + ".scope"),
        "statement": statement,
        "competing_claim_ids": _identifier_list(item["competing_claim_ids"], path + ".competing_claim_ids"),
        "needed_evidence": sorted(needed),
        "resolved_by_action_id": _nullable_identifier(item["resolved_by_action_id"], path + ".resolved_by_action_id"),
    }


def _projected_decision(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    base_fields = {"action_id", "action", "actor_id", "scope", "reason", "needed_evidence", "sequence"}
    resolved = "resolved_by_action_id" in item
    fields = set(base_fields) | ({"resolved_by_action_id"} if resolved else set())
    item = _exact(item, fields, path)
    action = require_string(item["action"], path + ".action")
    if action not in BLOCKING_ACTIONS:
        fail("blocking_action", path + ".action", "must be challenge, defer, or deprecate")
    sequence = item["sequence"]
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        fail("sequence", path + ".sequence", "must be a positive integer")
    result = {
        "action_id": _identifier(item["action_id"], path + ".action_id"),
        "action": action,
        "actor_id": _identifier(item["actor_id"], path + ".actor_id"),
        "scope": _scope(item["scope"], path + ".scope"),
        "reason": require_string(item["reason"], path + ".reason"),
        "needed_evidence": sorted(require_unique_strings(item["needed_evidence"], path + ".needed_evidence")),
        "sequence": sequence,
    }
    if resolved:
        result["resolved_by_action_id"] = _identifier(
            item["resolved_by_action_id"], path + ".resolved_by_action_id"
        )
    return result


def _teaching_scope(value: Any, path: str) -> Dict[str, Any]:
    fields = {"action_id", "scope", "active", "suspended_by_action_ids"}
    item = _exact(value, fields, path)
    active = item["active"]
    if not isinstance(active, bool):
        fail("type", path + ".active", "must be boolean")
    suspended = _identifier_list(
        item["suspended_by_action_ids"], path + ".suspended_by_action_ids", max_items=4096
    )
    if active == bool(suspended):
        fail("teaching_suspension", path, "active must be the inverse of having suspension actions")
    return {
        "action_id": _identifier(item["action_id"], path + ".action_id"),
        "scope": _scope(item["scope"], path + ".scope"),
        "active": active,
        "suspended_by_action_ids": suspended,
    }


def _view_entry(value: Any, path: str) -> Dict[str, Any]:
    fields = {
        "claim_id",
        "target_version",
        "selection",
        "base_claim_digest",
        "effective_scope",
        "status",
        "teaching_accepted",
        "validation_facets",
        "dissent",
        "unresolved_decisions",
        "resolved_decisions",
        "teaching_acceptance_scopes",
        "review_case_id",
        "action_ids",
        "authority_status",
    }
    item = _exact(value, fields, path)
    selection = require_string(item["selection"], path + ".selection")
    if selection not in {"included", "dissent", "excluded"}:
        fail("selection", path + ".selection", "must preserve included, dissent, or excluded state")
    digest = require_string(item["base_claim_digest"], path + ".base_claim_digest")
    if not _SHA256.fullmatch(digest):
        fail("snapshot_digest", path + ".base_claim_digest", "must be a lowercase SHA-256 digest")
    teaching = item["teaching_accepted"]
    if not isinstance(teaching, bool):
        fail("type", path + ".teaching_accepted", "must be boolean")
    if teaching and selection == "excluded":
        fail("excluded_teaching", path, "an excluded target cannot be served as teaching accepted")
    facets = [
        _projection_facet(row, "%s.validation_facets[%d]" % (path, index))
        for index, row in enumerate(require_list(item["validation_facets"], path + ".validation_facets"))
    ]
    dissent = [
        _projected_dissent(row, "%s.dissent[%d]" % (path, index))
        for index, row in enumerate(require_list(item["dissent"], path + ".dissent"))
    ]
    unresolved_decisions = [
        _projected_decision(row, "%s.unresolved_decisions[%d]" % (path, index))
        for index, row in enumerate(require_list(item["unresolved_decisions"], path + ".unresolved_decisions"))
    ]
    resolved_decisions = [
        _projected_decision(row, "%s.resolved_decisions[%d]" % (path, index))
        for index, row in enumerate(require_list(item["resolved_decisions"], path + ".resolved_decisions"))
    ]
    teaching_scopes = [
        _teaching_scope(row, "%s.teaching_acceptance_scopes[%d]" % (path, index))
        for index, row in enumerate(require_list(item["teaching_acceptance_scopes"], path + ".teaching_acceptance_scopes"))
    ]
    if item["authority_status"] != DECLARED_AUTHORITY_STATUS:
        fail("authority_status", path + ".authority_status", "review authority is declared, not verified")
    review_case_id = _nullable_identifier(item["review_case_id"], path + ".review_case_id")
    action_ids = _identifier_list(
        item["action_ids"], path + ".action_ids", max_items=4096, sort_result=False
    )
    if review_case_id is None and (action_ids or dissent or unresolved_decisions or resolved_decisions or teaching_scopes):
        fail("review_case_link", path, "actions and dissent require a review case")
    return {
        "claim_id": _identifier(item["claim_id"], path + ".claim_id"),
        "target_version": _identifier(item["target_version"], path + ".target_version"),
        "selection": selection,
        "base_claim_digest": digest,
        "effective_scope": _scope(item["effective_scope"], path + ".effective_scope"),
        "status": require_string(item["status"], path + ".status"),
        "teaching_accepted": teaching,
        "validation_facets": facets,
        "dissent": dissent,
        "unresolved_decisions": unresolved_decisions,
        "resolved_decisions": resolved_decisions,
        "teaching_acceptance_scopes": teaching_scopes,
        "review_case_id": review_case_id,
        "action_ids": action_ids,
        "authority_status": DECLARED_AUTHORITY_STATUS,
    }


def _excluded_claim(value: Any, path: str) -> Dict[str, Any]:
    fields = {"claim_id", "reason", "review_case_id", "action_ids"}
    item = _exact(value, fields, path)
    reason = require_string(item["reason"], path + ".reason")
    if reason not in {"outside_view_scope", "deprecated_in_scope", "retracted"}:
        fail("exclusion_reason", path + ".reason", "is unsupported")
    return {
        "claim_id": _identifier(item["claim_id"], path + ".claim_id"),
        "reason": reason,
        "review_case_id": _nullable_identifier(item["review_case_id"], path + ".review_case_id"),
        "action_ids": _identifier_list(
            item["action_ids"], path + ".action_ids", max_items=4096, sort_result=False
        ),
    }


def build_curated_view(
    *,
    card_id: str,
    claims: Sequence[Mapping[str, Any]],
    review_cases: Sequence[Mapping[str, Any]],
    scope: Mapping[str, Any],
    curator: Mapping[str, Any],
    labels: Sequence[Mapping[str, Any]],
    generated_at: str,
) -> Dict[str, Any]:
    """Overlay local cases on immutable claims without flattening disagreement."""

    view_card_id = _identifier(card_id, "$.card_id")
    view_scope = _scope(scope, "$.scope")
    view_curator = _view_actor(curator, "$.curator")
    if not _scope_subset(view_scope, view_curator["declared_authority"]["scope"]):
        fail("authority_scope", "$.curator.declared_authority.scope", "must contain the full curated-view scope")
    normalized_labels = []
    for index, raw in enumerate(labels):
        path = "$.labels[%d]" % index
        item = _exact(raw, {"language", "text"}, path)
        normalized_labels.append(
            {
                "language": require_string(item["language"], path + ".language"),
                "text": require_string(item["text"], path + ".text"),
            }
        )
    normalized_claims = [validate_claim(claim) for claim in claims]
    claim_ids = [claim["identity"]["global_id"] for claim in normalized_claims]
    if len(claim_ids) != len(set(claim_ids)):
        fail("duplicate_claim", "$.claims", "must not repeat a base claim")

    by_target: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for index, raw in enumerate(review_cases):
        case = validate_review_case(raw)
        target = case["target"]
        if target["kind"] != "claim":
            fail("view_target", "$.review_cases[%d]" % index, "curated claim views accept claim cases only")
        if target["card_id"] != view_card_id:
            fail("view_card", "$.review_cases[%d].target.card_id" % index, "must match the curated Card")
        key = (target["target_id"], target["target_version"])
        if key in by_target:
            fail("duplicate_review_case", "$.review_cases", "one immutable target version has exactly one case")
        by_target[key] = case
    claim_keys = {
        (claim["identity"]["global_id"], claim["identity"]["version"])
        for claim in normalized_claims
    }
    if set(by_target) - claim_keys:
        fail("orphan_review_case", "$.review_cases", "every case must overlay a supplied immutable claim version")

    entries = []
    included_ids = []
    excluded_claims = []
    dissent_ids: Set[str] = set()
    known_claim_ids = set(claim_ids)
    for claim in normalized_claims:
        identity = claim["identity"]
        claim_id = identity["global_id"]
        case = by_target.get((claim_id, identity["version"]))
        projection = None if case is None else project_review_case(case)
        if case is not None:
            target = case["target"]
            if target["origin_actor_id"] != claim["author"]["actor_id"]:
                fail("target_snapshot", "$.review_cases", "origin actor does not match the immutable claim")
            if target["snapshot_digest"] != target_snapshot_digest(claim):
                fail("target_snapshot", "$.review_cases", "snapshot digest does not match the immutable claim")

        effective_scope = claim["scope"] if projection is None else projection["effective_scope"]
        selection = "included"
        exclusion_reason = None
        if not _scope_overlaps(view_scope, effective_scope):
            selection = "excluded"
            exclusion_reason = "outside_view_scope"
        elif projection is not None and projection["terminal"]:
            selection = "excluded"
            exclusion_reason = "retracted"
        elif projection is not None and any(
            row["active"] and _scope_overlaps(view_scope, row["scope"])
            for row in projection["serving_exclusions"]
        ):
            selection = "excluded"
            exclusion_reason = "deprecated_in_scope"
        elif projection is not None and projection["dissent"]:
            selection = "dissent"

        if selection == "excluded":
            excluded_claims.append(
                {
                    "claim_id": claim_id,
                    "reason": exclusion_reason,
                    "review_case_id": None if projection is None else projection["review_case_id"],
                    "action_ids": [] if projection is None else projection["action_ids"],
                }
            )
        else:
            included_ids.append(claim_id)
        if selection == "dissent":
            dissent_ids.add(claim_id)
        if selection != "excluded" and claim["competes_with"]:
            dissent_ids.add(claim_id)
            dissent_ids.update(set(claim["competes_with"]) & known_claim_ids)
        if projection is not None:
            for row in projection["dissent"]:
                for competing_id in row["competing_claim_ids"]:
                    if competing_id in known_claim_ids:
                        dissent_ids.add(competing_id)

        teaching_accepted = False
        if projection is not None and selection != "excluded":
            teaching_accepted = any(
                row["active"] and _scope_subset(view_scope, row["scope"])
                for row in projection["teaching_acceptance_scopes"]
            )
        entries.append(
            {
                "claim_id": claim_id,
                "target_version": identity["version"],
                "selection": selection,
                "base_claim_digest": target_snapshot_digest(claim),
                "effective_scope": copy.deepcopy(effective_scope),
                "status": claim["identity"]["lifecycle"] if projection is None else projection["status"],
                "teaching_accepted": teaching_accepted,
                "validation_facets": copy.deepcopy(claim["validation_facets"] if projection is None else projection["validation_facets"]),
                "dissent": [] if projection is None else copy.deepcopy(projection["dissent"]),
                "unresolved_decisions": [] if projection is None else copy.deepcopy(projection["unresolved_decisions"]),
                "resolved_decisions": [] if projection is None else copy.deepcopy(projection["resolved_decisions"]),
                "teaching_acceptance_scopes": [] if projection is None else copy.deepcopy(projection["teaching_acceptance_scopes"]),
                "review_case_id": None if projection is None else projection["review_case_id"],
                "action_ids": [] if projection is None else projection["action_ids"],
                "authority_status": DECLARED_AUTHORITY_STATUS,
            }
        )

    # A competing claim is dissent in the view only while it remains included.
    dissent_claim_ids = sorted(dissent_ids & set(included_ids))
    included_claim_ids = sorted(included_ids)
    for entry in entries:
        if entry["claim_id"] in dissent_claim_ids and entry["selection"] != "excluded":
            entry["selection"] = "dissent"
    entries.sort(key=lambda row: row["claim_id"])
    excluded_claims.sort(key=lambda row: row["claim_id"])
    generated = _timestamp(generated_at, "$.generated_at")
    view_seed = {
        "card_id": view_card_id,
        "scope": view_scope,
        "claim_versions": [[row["claim_id"], row["target_version"]] for row in entries],
        "review_heads": [[row["review_case_id"], row["action_ids"][-1] if row["action_ids"] else None] for row in entries],
        "curator_id": view_curator["actor_id"],
    }
    view = {
        "schema_version": CURATED_VIEW_SCHEMA,
        "view_id": "curated-view:" + str(uuid.uuid5(uuid.NAMESPACE_URL, _canonical_json(view_seed))),
        "card_id": view_card_id,
        "labels": normalized_labels,
        "scope": view_scope,
        "curator": view_curator,
        "generated_at": generated,
        "view_authority": LOCAL_VIEW_AUTHORITY,
        "privacy_class": REVIEW_PRIVACY_CLASS,
        "export_class": REVIEW_EXPORT_CLASS,
        "included_claim_ids": included_claim_ids,
        "dissent_claim_ids": dissent_claim_ids,
        "excluded_claims": excluded_claims,
        "claim_entries": entries,
        "extensions": {},
    }
    return validate_governance_curated_view(view)


def validate_governance_curated_view(value: Any) -> Dict[str, Any]:
    fields = {
        "schema_version",
        "view_id",
        "card_id",
        "labels",
        "scope",
        "curator",
        "generated_at",
        "view_authority",
        "privacy_class",
        "export_class",
        "included_claim_ids",
        "dissent_claim_ids",
        "excluded_claims",
        "claim_entries",
        "extensions",
    }
    item = _exact(value, fields, "$")
    if item["schema_version"] != CURATED_VIEW_SCHEMA:
        fail("schema_version", "$.schema_version", "must use the curated-view schema")
    if item["view_authority"] != LOCAL_VIEW_AUTHORITY:
        fail("view_authority", "$.view_authority", "must remain a local projection, not consensus")
    if item["privacy_class"] != REVIEW_PRIVACY_CLASS or item["export_class"] != REVIEW_EXPORT_CLASS:
        fail("view_custody", "$", "curated workbench views remain local-private")
    included = _identifier_list(item["included_claim_ids"], "$.included_claim_ids", max_items=4096)
    dissent = _identifier_list(item["dissent_claim_ids"], "$.dissent_claim_ids", max_items=4096)
    if set(dissent) - set(included):
        fail("dissent_hidden", "$.dissent_claim_ids", "dissent must remain visible in the included set")
    labels = []
    for index, raw in enumerate(require_list(item["labels"], "$.labels")):
        path = "$.labels[%d]" % index
        label = _exact(raw, {"language", "text"}, path)
        labels.append(
            {
                "language": require_string(label["language"], path + ".language"),
                "text": require_string(label["text"], path + ".text"),
            }
        )
    entries = [
        _view_entry(row, "$.claim_entries[%d]" % index)
        for index, row in enumerate(require_list(item["claim_entries"], "$.claim_entries"))
    ]
    entries.sort(key=lambda row: row["claim_id"])
    entry_ids = [row["claim_id"] for row in entries]
    if len(entry_ids) != len(set(entry_ids)):
        fail("duplicate_claim", "$.claim_entries", "must not repeat a claim")
    excluded_claims = [
        _excluded_claim(row, "$.excluded_claims[%d]" % index)
        for index, row in enumerate(require_list(item["excluded_claims"], "$.excluded_claims"))
    ]
    excluded_claims.sort(key=lambda row: row["claim_id"])
    excluded_ids = [row["claim_id"] for row in excluded_claims]
    if len(excluded_ids) != len(set(excluded_ids)):
        fail("duplicate_claim", "$.excluded_claims", "must not repeat an exclusion")
    if set(included) & set(excluded_ids):
        fail("view_partition", "$", "a claim cannot be both served and excluded")
    if set(included) | set(excluded_ids) != set(entry_ids):
        fail("view_partition", "$", "included and excluded IDs must cover every claim entry")
    for entry in entries:
        expected = "excluded" if entry["claim_id"] in set(excluded_ids) else (
            "dissent" if entry["claim_id"] in set(dissent) else "included"
        )
        if entry["selection"] != expected:
            fail("view_partition", "$.claim_entries", "selection must match the plural view indexes")
    normalized_scope = _scope(item["scope"], "$.scope")
    normalized_curator = _view_actor(item["curator"], "$.curator")
    if not _scope_subset(normalized_scope, normalized_curator["declared_authority"]["scope"]):
        fail("authority_scope", "$.curator.declared_authority.scope", "must contain the full curated-view scope")
    view_seed = {
        "card_id": _identifier(item["card_id"], "$.card_id"),
        "scope": normalized_scope,
        "claim_versions": [[row["claim_id"], row["target_version"]] for row in entries],
        "review_heads": [
            [row["review_case_id"], row["action_ids"][-1] if row["action_ids"] else None]
            for row in entries
        ],
        "curator_id": normalized_curator["actor_id"],
    }
    expected_view_id = "curated-view:" + str(uuid.uuid5(uuid.NAMESPACE_URL, _canonical_json(view_seed)))
    if item["view_id"] != expected_view_id:
        fail("view_id", "$.view_id", "must derive from Card, scope, target versions, review heads, and curator")
    return {
        "schema_version": CURATED_VIEW_SCHEMA,
        "view_id": expected_view_id,
        "card_id": view_seed["card_id"],
        "labels": labels,
        "scope": normalized_scope,
        "curator": normalized_curator,
        "generated_at": _timestamp(item["generated_at"], "$.generated_at"),
        "view_authority": LOCAL_VIEW_AUTHORITY,
        "privacy_class": REVIEW_PRIVACY_CLASS,
        "export_class": REVIEW_EXPORT_CLASS,
        "included_claim_ids": included,
        "dissent_claim_ids": dissent,
        "excluded_claims": excluded_claims,
        "claim_entries": entries,
        "extensions": validate_extensions(item["extensions"], "$.extensions"),
    }


__all__ = [
    "ATTESTATION_FACETS",
    "CURATED_VIEW_SCHEMA",
    "DECLARED_AUTHORITY_STATUS",
    "LOCAL_VIEW_AUTHORITY",
    "REVIEW_ACTIONS",
    "REVIEW_ACTION_SCHEMA",
    "REVIEW_CASE_SCHEMA",
    "append_review_action",
    "build_curated_view",
    "make_review_target",
    "open_review_case",
    "project_review_case",
    "review_action_id_for",
    "review_case_id_for",
    "target_snapshot_digest",
    "validate_governance_curated_view",
    "validate_review_case",
]
