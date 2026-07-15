"""Origin-owned, receipt-only artifact conflict and lineage mechanics.

Lineage records contain exact content references and policy metadata, never an
artifact payload.  Projection is a set operation: input order and timestamps do
not select linguistic or cultural truth.  Only explicit signed actions relate,
scope, compensate, retract, or withdraw a branch.
"""

from __future__ import annotations

import copy
from datetime import datetime
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from ..contracts import (
    ContractError,
    SEMVER_RE,
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_string,
    require_unique_strings,
)
from ..events import canonical_json, sha256_hex


LINEAGE_ACTION_SCHEMA = "hapa.language.artifact-lineage-action.v1"
LINEAGE_RECEIPT_SCHEMA = "hapa.language.artifact-lineage.v1"
CONFLICT_PROJECTION_SCHEMA = "hapa.language.artifact-conflict-projection.v1"
LINEAGE_EVENT_TYPE = "peer.artifact_lineage.published"
LINEAGE_AGGREGATE_TYPE = "artifact_lineage"
LINEAGE_PAYLOAD_KIND = "artifact_lineage"

LINEAGE_ACTIONS = frozenset(
    {"fork", "cite", "merge", "supersede", "retract", "withdraw", "compensate"}
)
MERGE_STRATEGIES = frozenset({"explicit_synthesis", "presentation_mvr"})
TERMINAL_ACTIONS = frozenset({"retract", "withdraw"})
PRESENTATION_FIELDS = frozenset(
    {"card_form", "density", "collapsed_sections", "media_visibility"}
)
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

# Cross-runtime Hapa public-label predicate.  The explicit blank set is Unicode
# White_Space plus U+FEFF (ECMAScript's BOM whitespace); the deny set is every
# C0/C1 control plus the surrogate range, which is not Unicode scalar text.
# Keep this exact source string synchronized with the action schema and Node.
PUBLIC_IDENTIFIER_PATTERN = (
    r"^(?![\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f"
    r"\u205f\u3000\ufeff]*(?![\s\S]))"
    r"[^\u0000-\u001f\u007f-\u009f\ud800-\udfff]+(?![\s\S])"
)

# Identity-bearing fields are opaque ASCII tokens, not prose channels.  Scope
# labels deliberately use PUBLIC_IDENTIFIER_PATTERN instead and remain an
# explicit public-publication surface requiring semantic review.
OPAQUE_IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9:._/-]*(?![\s\S])"

_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_KIND = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,255}$")
_REASON = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
_CANONICAL_UTC = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"
)
_PUBLIC_IDENTIFIER = re.compile(PUBLIC_IDENTIFIER_PATTERN)
_OPAQUE_IDENTIFIER = re.compile(OPAQUE_IDENTIFIER_PATTERN)
_ACTION_ID_PREFIX = "urn:hapa:language:lineage-action:"
_RECEIPT_ID_PREFIX = "urn:hapa:language:lineage-receipt:"
_PROJECTION_ID_PREFIX = "urn:hapa:language:conflict-projection:"

_REF_FIELDS = frozenset({"artifact_kind", "artifact_id", "version", "digest"})
_ACTION_FIELDS = frozenset(
    {
        "schema_version",
        "action_id",
        "action",
        "strategy",
        "occurred_at",
        "actor_ref",
        "card_id",
        "card_version",
        "inputs",
        "result",
        "expected_heads",
        "scope",
        "evidence_refs",
        "governance_ref",
        "presentation",
        "withdrawal",
        "compensates_action_id",
        "publication",
        "request_digest",
        "inverse",
        "extensions",
    }
)
_RECEIPT_FIELDS = frozenset(
    {
        "schema_version",
        "kind",
        "receipt_id",
        "origin_key",
        "action",
        "tombstone",
        "receipt_digest",
    }
)


def _exact(value: Any, fields: Iterable[str], path: str) -> Mapping[str, Any]:
    item = require_mapping(value, path)
    names = set(fields)
    require_fields(item, names, path)
    reject_unknown_fields(item, names, path, allow_extensions=False)
    return item


def _hex(value: Any, path: str) -> str:
    result = require_string(value, path)
    if _HEX_64.fullmatch(result) is None:
        fail("sha256", path, "must be a lowercase SHA-256 digest")
    return result


def _safe_key(value: Any, path: str) -> str:
    result = require_string(value, path)
    if _SAFE_KEY.fullmatch(result) is None:
        fail("key_id", path, "must be a bounded signing-key identifier")
    return result


def _timestamp(value: Any, path: str) -> str:
    result = require_string(value, path)
    if _CANONICAL_UTC.fullmatch(result) is None:
        fail("timestamp", path, "must be an RFC 3339 UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(result[:-1] + "+00:00")
    except ValueError:
        fail("timestamp", path, "must be an RFC 3339 UTC timestamp ending in Z")
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        fail("timestamp", path, "must identify UTC")
    return result


def _bounded_public_label(value: Any, path: str, *, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or _PUBLIC_IDENTIFIER.fullmatch(value) is None
    ):
        fail("public_label", path, "must be bounded Unicode scalar public-label text")
    return value


def _bounded_opaque_identifier(value: Any, path: str, *, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or _OPAQUE_IDENTIFIER.fullmatch(value) is None
    ):
        fail("opaque_identifier", path, "must be a bounded opaque ASCII identifier")
    return value


def _lineage_action_identifier(value: Any, path: str) -> str:
    action_id = _bounded_opaque_identifier(value, path, maximum=512)
    if not action_id.startswith(_ACTION_ID_PREFIX):
        fail("action_id", path, "must be a Hapa lineage action identifier")
    _bounded_opaque_identifier(
        action_id[len(_ACTION_ID_PREFIX) :],
        path,
        maximum=512 - len(_ACTION_ID_PREFIX),
    )
    return action_id


def _reason(value: Any, path: str) -> str:
    result = require_string(value, path)
    if len(result) > 128 or _REASON.fullmatch(result) is None:
        fail("reason_code", path, "must be a bounded machine-readable reason code")
    return result


def validate_artifact_ref(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate an exact immutable artifact reference.

    Version may be null only for immutable media, whose digest is its version.
    """

    item = _exact(value, _REF_FIELDS, path)
    artifact_kind = require_string(item["artifact_kind"], path + ".artifact_kind")
    if _KIND.fullmatch(artifact_kind) is None:
        fail("artifact_kind", path + ".artifact_kind", "must be lower snake case")
    artifact_id = _bounded_opaque_identifier(
        item["artifact_id"], path + ".artifact_id", maximum=1024
    )
    version = item["version"]
    if version is None:
        if artifact_kind != "media":
            fail("version", path + ".version", "may be null only for immutable media")
    else:
        version = require_string(version, path + ".version")
        if SEMVER_RE.fullmatch(version) is None:
            fail("semver", path + ".version", "must use semantic version syntax")
    return {
        "artifact_kind": artifact_kind,
        "artifact_id": artifact_id,
        "version": version,
        "digest": _hex(item["digest"], path + ".digest"),
    }


def _ref_key(value: Mapping[str, Any]) -> str:
    return canonical_json(value)


def _refs(
    value: Any,
    path: str,
    *,
    require_canonical_order: bool = True,
) -> List[Dict[str, Any]]:
    items = [
        validate_artifact_ref(raw, "%s[%d]" % (path, index))
        for index, raw in enumerate(require_list(value, path))
    ]
    keys = [_ref_key(item) for item in items]
    if len(keys) != len(set(keys)):
        fail("unique", path, "must not repeat an exact ArtifactRef")
    ordered = sorted(items, key=_ref_key)
    if require_canonical_order and keys != sorted(keys):
        fail(
            "canonical_order",
            path,
            "ArtifactRef sets must use canonical wire order",
        )
    return ordered


def _empty_extensions(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    if item:
        fail("extensions", path, "lineage v1 extensions must be exactly empty")
    return {}


def _optional_ref(value: Any, path: str) -> Optional[Dict[str, Any]]:
    return None if value is None else validate_artifact_ref(value, path)


def _actor_ref(value: Any, path: str) -> Dict[str, str]:
    item = _exact(value, {"actor_id", "key_id"}, path)
    actor_id = _bounded_opaque_identifier(
        item["actor_id"], path + ".actor_id", maximum=512
    )
    return {"actor_id": actor_id, "key_id": _safe_key(item["key_id"], path + ".key_id")}


def _scope(value: Any, path: str) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    item = _exact(value, SCOPE_FIELDS, path)
    result: Dict[str, Any] = {}
    for field in SCOPE_LIST_FIELDS:
        values = require_unique_strings(item[field], path + "." + field)
        result[field] = [
            _bounded_public_label(
                raw, "%s.%s[%d]" % (path, field, index), maximum=256
            )
            for index, raw in enumerate(values)
        ]
    time_value = _exact(item["time"], {"start", "end"}, path + ".time")
    normalized_time: Dict[str, Optional[str]] = {}
    for field in ("start", "end"):
        raw = time_value[field]
        normalized_time[field] = (
            None if raw is None else _timestamp(raw, path + ".time." + field)
        )
    if normalized_time["start"] is not None and normalized_time["end"] is not None:
        start = datetime.fromisoformat(normalized_time["start"][:-1] + "+00:00")
        end = datetime.fromisoformat(normalized_time["end"][:-1] + "+00:00")
        if start > end:
            fail("scope_time_order", path + ".time", "start must not be after end")
    result["time"] = normalized_time
    return result


def _presentation(value: Any, path: str) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    item = require_mapping(value, path)
    if not item:
        fail("min_properties", path, "must contain at least one presentation operation")
    reject_unknown_fields(item, PRESENTATION_FIELDS, path, allow_extensions=False)
    result: Dict[str, Any] = {}
    if "card_form" in item:
        card_form = require_string(item["card_form"], path + ".card_form")
        if card_form not in {"chip", "mini", "standard", "detail", "hero"}:
            fail("card_form", path + ".card_form", "is unsupported")
        result["card_form"] = card_form
    if "density" in item:
        density = require_string(item["density"], path + ".density")
        if density not in {"compact", "comfortable", "expanded"}:
            fail("density", path + ".density", "is unsupported")
        result["density"] = density
    if "collapsed_sections" in item:
        sections = require_unique_strings(
            item["collapsed_sections"], path + ".collapsed_sections"
        )
        result["collapsed_sections"] = [
            _bounded_opaque_identifier(
                section,
                "%s.collapsed_sections[%d]" % (path, index),
                maximum=128,
            )
            for index, section in enumerate(sections)
        ]
    if "media_visibility" in item:
        visibility = require_string(item["media_visibility"], path + ".media_visibility")
        if visibility not in {"auto", "visible", "hidden"}:
            fail("media_visibility", path + ".media_visibility", "is unsupported")
        result["media_visibility"] = visibility
    return {key: result[key] for key in sorted(result)}


def _withdrawal(value: Any, path: str) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    item = _exact(
        value,
        {"reason_code", "protected_payload_retained", "media_access", "replicated_bytes"},
        path,
    )
    if item["protected_payload_retained"] is not False:
        fail("withdrawal_payload", path + ".protected_payload_retained", "must be false")
    if item["media_access"] != "withdraw_where_possible":
        fail("media_access", path + ".media_access", "must state the bounded withdrawal behavior")
    if item["replicated_bytes"] != "may_remain":
        fail("replicated_bytes", path + ".replicated_bytes", "must not promise peer erasure")
    return {
        "reason_code": _reason(item["reason_code"], path + ".reason_code"),
        "protected_payload_retained": False,
        "media_access": "withdraw_where_possible",
        "replicated_bytes": "may_remain",
    }


def _publication(value: Any, path: str) -> Dict[str, str]:
    item = _exact(
        value,
        {"privacy_class", "export_class", "payload_policy", "acknowledgement_state"},
        path,
    )
    privacy_class = item["privacy_class"]
    if privacy_class not in {"public_knowledge", "public_contribution"}:
        fail("privacy_class", path + ".privacy_class", "must be a public class")
    expected = {
        "privacy_class": privacy_class,
        "export_class": "public_feed",
        "payload_policy": "receipt_only",
        "acknowledgement_state": "pending",
    }
    if dict(item) != expected:
        fail("publication", path, "must use the receipt-only pending public-feed policy")
    return expected


def _inverse(value: Any, path: str) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    item = _exact(value, {"action", "compensates_action_id", "available"}, path)
    if (
        item["action"] != "compensate"
        or item["available"] is not True
        or not isinstance(item["compensates_action_id"], str)
    ):
        fail("inverse", path, "must describe an available append-only compensation")
    return {
        "action": "compensate",
        "compensates_action_id": _lineage_action_identifier(
            item["compensates_action_id"], path + ".compensates_action_id"
        ),
        "available": True,
    }


def _semver_key(value: str) -> Tuple[int, int, int, int, Tuple[Tuple[int, Any], ...]]:
    core_and_pre = value.split("+", 1)[0]
    core, separator, prerelease = core_and_pre.partition("-")
    major, minor, patch = (int(part) for part in core.split("."))
    identifiers: Tuple[Tuple[int, Any], ...] = tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in prerelease.split(".")
        if part
    )
    return (major, minor, patch, 0 if separator else 1, identifiers)


def _action_semantics(item: Mapping[str, Any], path: str) -> None:
    action = item["action"]
    strategy = item["strategy"]
    inputs = item["inputs"]
    result = item["result"]
    presentation = item["presentation"]
    withdrawal = item["withdrawal"]
    compensation = item["compensates_action_id"]
    inverse = item["inverse"]
    if action == "fork" and (len(inputs) != 1 or result is None):
        fail("action_shape", path, "fork requires one input and one exact result")
    if action == "cite" and (not inputs or result is not None):
        fail("action_shape", path, "cite requires inputs and no synthesized result")
    if action == "merge":
        if strategy not in MERGE_STRATEGIES or len(inputs) < 2:
            fail("merge_strategy", path + ".strategy", "merge requires an explicit registered strategy and two inputs")
        if strategy == "explicit_synthesis" and result is None:
            fail("merge_result", path + ".result", "explicit_synthesis requires an exact result")
        if strategy == "presentation_mvr" and result is not None:
            fail("merge_result", path + ".result", "presentation_mvr cannot synthesize a knowledge artifact")
    elif strategy is not None:
        fail("strategy", path + ".strategy", "is reserved for merge actions")
    if action == "supersede" and (not inputs or result is None or item["scope"] is None):
        fail("action_shape", path, "supersede requires inputs, result, and an explicit scope")
    if action in TERMINAL_ACTIONS and (len(inputs) != 1 or result is not None):
        fail("action_shape", path, "%s requires one exact target and no result" % action)
    if action == "compensate" and (inputs or result is not None or not compensation):
        fail("action_shape", path, "compensate requires only a prior action identifier")
    if action != "compensate" and compensation is not None:
        fail("compensation", path + ".compensates_action_id", "is reserved for compensate")
    if action == "merge" and strategy == "presentation_mvr":
        if presentation is None:
            fail("presentation", path + ".presentation", "presentation_mvr requires typed operations")
    elif presentation is not None:
        fail("presentation", path + ".presentation", "is reserved for presentation_mvr")
    if action == "withdraw":
        if withdrawal is None:
            fail("withdrawal", path + ".withdrawal", "withdraw requires a minimized withdrawal fact")
    elif withdrawal is not None:
        fail("withdrawal", path + ".withdrawal", "is reserved for withdraw")
    if action in TERMINAL_ACTIONS | {"compensate"}:
        if inverse is not None:
            fail("inverse", path + ".inverse", "%s cannot advertise an inverse" % action)
    elif inverse is None or inverse["compensates_action_id"] != item["action_id"]:
        fail("inverse", path + ".inverse", "must point back to this exact action")
    if result is not None and any(_ref_key(ref) == _ref_key(result) for ref in inputs):
        fail("self_reference", path + ".result", "must differ from every input")
    expected = {_ref_key(ref) for ref in item["expected_heads"]}
    input_keys = {_ref_key(ref) for ref in inputs}
    if action in {"fork", "merge", "supersede", "retract", "withdraw"}:
        if expected != input_keys:
            fail(
                "expected_head_cas",
                path + ".expected_heads",
                "must exactly equal the mutation inputs without omitted or extra heads",
            )
    elif expected:
        fail("expected_head_cas", path + ".expected_heads", "is reserved for head mutations")
    if result is not None and action in {"fork", "merge", "supersede"}:
        if result["artifact_kind"] == "media" or result["version"] is None:
            fail("immutable_media", path + ".result", "immutable media cannot be a lineage revision result")
        if any(ref["artifact_kind"] != result["artifact_kind"] for ref in inputs):
            fail("artifact_kind", path + ".result", "lineage revisions must retain artifact kind")
        same_identity = [ref for ref in inputs if ref["artifact_id"] == result["artifact_id"]]
        if action == "supersede" and len(same_identity) != len(inputs):
            fail("supersede_identity", path + ".result", "scoped supersession must retain artifact identity")
        for ref in same_identity:
            if ref["version"] is None or _semver_key(result["version"]) <= _semver_key(ref["version"]):
                fail("version_ancestry", path + ".result.version", "must advance every same-identity input")


def _normalize_lineage_action(
    value: Any,
    path: str,
    *,
    require_canonical_order: bool,
    verify_digest: bool,
) -> Dict[str, Any]:
    item = _exact(value, _ACTION_FIELDS, path)
    if item["schema_version"] != LINEAGE_ACTION_SCHEMA:
        fail("schema_version", path + ".schema_version", "unsupported lineage action schema")
    action_id = _lineage_action_identifier(item["action_id"], path + ".action_id")
    action = require_string(item["action"], path + ".action")
    if action not in LINEAGE_ACTIONS:
        fail("lineage_action", path + ".action", "is unsupported")
    strategy = item["strategy"]
    if strategy is not None:
        strategy = require_string(strategy, path + ".strategy")
    actor_ref = _actor_ref(item["actor_ref"], path + ".actor_ref")
    card_id = _bounded_opaque_identifier(
        item["card_id"], path + ".card_id", maximum=1024
    )
    card_version = require_string(item["card_version"], path + ".card_version")
    if SEMVER_RE.fullmatch(card_version) is None:
        fail("semver", path + ".card_version", "must use semantic version syntax")
    inputs = _refs(
        item["inputs"],
        path + ".inputs",
        require_canonical_order=require_canonical_order,
    )
    expected_heads = _refs(
        item["expected_heads"],
        path + ".expected_heads",
        require_canonical_order=require_canonical_order,
    )
    evidence_refs = _refs(
        item["evidence_refs"],
        path + ".evidence_refs",
        require_canonical_order=require_canonical_order,
    )
    compensation = item["compensates_action_id"]
    if compensation is not None:
        compensation = _lineage_action_identifier(
            compensation, path + ".compensates_action_id"
        )
    normalized: Dict[str, Any] = {
        "schema_version": LINEAGE_ACTION_SCHEMA,
        "action_id": action_id,
        "action": action,
        "strategy": strategy,
        "occurred_at": _timestamp(item["occurred_at"], path + ".occurred_at"),
        "actor_ref": actor_ref,
        "card_id": card_id,
        "card_version": card_version,
        "inputs": inputs,
        "result": _optional_ref(item["result"], path + ".result"),
        "expected_heads": expected_heads,
        "scope": _scope(item["scope"], path + ".scope"),
        "evidence_refs": evidence_refs,
        "governance_ref": _optional_ref(item["governance_ref"], path + ".governance_ref"),
        "presentation": _presentation(item["presentation"], path + ".presentation"),
        "withdrawal": _withdrawal(item["withdrawal"], path + ".withdrawal"),
        "compensates_action_id": compensation,
        "publication": _publication(item["publication"], path + ".publication"),
        "request_digest": _hex(item["request_digest"], path + ".request_digest"),
        "inverse": _inverse(item["inverse"], path + ".inverse"),
        "extensions": _empty_extensions(item["extensions"], path + ".extensions"),
    }
    _action_semantics(normalized, path)
    if verify_digest:
        expected_digest = sha256_hex(
            canonical_json(
                {
                    key: item_value
                    for key, item_value in normalized.items()
                    if key != "request_digest"
                }
            )
        )
        if normalized["request_digest"] != expected_digest:
            fail(
                "request_digest",
                path + ".request_digest",
                "does not match the canonical action request",
            )
    return normalized


def validate_lineage_action(value: Any, path: str = "$") -> Dict[str, Any]:
    return _normalize_lineage_action(
        value,
        path,
        require_canonical_order=True,
        verify_digest=True,
    )


def create_lineage_action(
    *,
    action_id: str,
    action: str,
    actor_ref: Mapping[str, Any],
    card_id: str,
    card_version: str,
    inputs: Sequence[Mapping[str, Any]],
    result: Optional[Mapping[str, Any]],
    expected_heads: Sequence[Mapping[str, Any]],
    occurred_at: str,
    strategy: Optional[str] = None,
    scope: Optional[Mapping[str, Any]] = None,
    evidence_refs: Sequence[Mapping[str, Any]] = (),
    governance_ref: Optional[Mapping[str, Any]] = None,
    presentation: Optional[Mapping[str, Any]] = None,
    withdrawal: Optional[Mapping[str, Any]] = None,
    compensates_action_id: Optional[str] = None,
    publication: Optional[Mapping[str, Any]] = None,
    inverse: Any = "auto",
    extensions: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    if inverse == "auto":
        inverse_value = (
            None
            if action in TERMINAL_ACTIONS | {"compensate"}
            else {
                "action": "compensate",
                "compensates_action_id": action_id,
                "available": True,
            }
        )
    else:
        inverse_value = copy.deepcopy(inverse)
    value: Dict[str, Any] = {
        "schema_version": LINEAGE_ACTION_SCHEMA,
        "action_id": action_id,
        "action": action,
        "strategy": strategy,
        "occurred_at": occurred_at,
        "actor_ref": copy.deepcopy(dict(actor_ref)),
        "card_id": card_id,
        "card_version": card_version,
        "inputs": [copy.deepcopy(dict(item)) for item in inputs],
        "result": copy.deepcopy(dict(result)) if result is not None else None,
        "expected_heads": [copy.deepcopy(dict(item)) for item in expected_heads],
        "scope": copy.deepcopy(dict(scope)) if scope is not None else None,
        "evidence_refs": [copy.deepcopy(dict(item)) for item in evidence_refs],
        "governance_ref": copy.deepcopy(dict(governance_ref)) if governance_ref is not None else None,
        "presentation": copy.deepcopy(dict(presentation)) if presentation is not None else None,
        "withdrawal": copy.deepcopy(dict(withdrawal)) if withdrawal is not None else None,
        "compensates_action_id": compensates_action_id,
        "publication": copy.deepcopy(
            dict(
                publication
                or {
                    "privacy_class": "public_knowledge",
                    "export_class": "public_feed",
                    "payload_policy": "receipt_only",
                    "acknowledgement_state": "pending",
                }
            )
        ),
        "request_digest": "0" * 64,
        "inverse": inverse_value,
        "extensions": copy.deepcopy(dict(extensions or {})),
    }
    # Normalize and reject all free string fields before canonical UTF-8
    # encoding. This makes an unpaired surrogate a stable ContractError rather
    # than leaking a UnicodeEncodeError from digest construction.
    normalized = _normalize_lineage_action(
        value,
        "$",
        require_canonical_order=False,
        verify_digest=False,
    )
    normalized["request_digest"] = sha256_hex(
        canonical_json(
            {
                key: raw
                for key, raw in normalized.items()
                if key != "request_digest"
            }
        )
    )
    return validate_lineage_action(normalized)


def validate_lineage_receipt(value: Any, path: str = "$") -> Dict[str, Any]:
    item = _exact(value, _RECEIPT_FIELDS, path)
    if item["schema_version"] != LINEAGE_RECEIPT_SCHEMA or item["kind"] != LINEAGE_PAYLOAD_KIND:
        fail("schema_version", path, "unsupported artifact-lineage feed payload")
    action = validate_lineage_action(item["action"], path + ".action")
    origin_key = _safe_key(item["origin_key"], path + ".origin_key")
    if action["actor_ref"]["key_id"] != origin_key:
        fail("origin_key", path + ".origin_key", "must equal the action actor signing key")
    receipt_id = require_string(item["receipt_id"], path + ".receipt_id")
    if receipt_id != _RECEIPT_ID_PREFIX + action["request_digest"]:
        fail("receipt_id", path + ".receipt_id", "must derive from the exact action request")
    tombstone = item["tombstone"]
    if action["action"] in TERMINAL_ACTIONS:
        expected_state = "retracted" if action["action"] == "retract" else "withdrawn"
        tombstone_item = _exact(
            tombstone, {"state", "target", "protected_payload_retained"}, path + ".tombstone"
        )
        target = validate_artifact_ref(tombstone_item["target"], path + ".tombstone.target")
        if (
            tombstone_item["state"] != expected_state
            or tombstone_item["protected_payload_retained"] is not False
            or _ref_key(target) != _ref_key(action["inputs"][0])
        ):
            fail("tombstone", path + ".tombstone", "must be an exact receipt-only terminal fact")
        normalized_tombstone: Optional[Dict[str, Any]] = {
            "state": expected_state,
            "target": target,
            "protected_payload_retained": False,
        }
    else:
        if tombstone is not None:
            fail("tombstone", path + ".tombstone", "is reserved for retract and withdraw")
        normalized_tombstone = None
    normalized: Dict[str, Any] = {
        "schema_version": LINEAGE_RECEIPT_SCHEMA,
        "kind": LINEAGE_PAYLOAD_KIND,
        "receipt_id": receipt_id,
        "origin_key": origin_key,
        "action": action,
        "tombstone": normalized_tombstone,
    }
    expected_digest = sha256_hex(canonical_json(normalized))
    if item["receipt_digest"] != expected_digest:
        fail("receipt_digest", path + ".receipt_digest", "does not match the canonical receipt")
    normalized["receipt_digest"] = expected_digest
    return normalized


def create_lineage_receipt(action: Mapping[str, Any], *, origin_key: str) -> Dict[str, Any]:
    normalized_action = validate_lineage_action(action)
    origin = _safe_key(origin_key, "$.origin_key")
    if normalized_action["actor_ref"]["key_id"] != origin:
        fail("origin_key", "$.origin_key", "must equal actor_ref.key_id")
    receipt: Dict[str, Any] = {
        "schema_version": LINEAGE_RECEIPT_SCHEMA,
        "kind": LINEAGE_PAYLOAD_KIND,
        "receipt_id": _RECEIPT_ID_PREFIX + normalized_action["request_digest"],
        "origin_key": origin,
        "action": normalized_action,
        "tombstone": (
            {
                "state": "retracted" if normalized_action["action"] == "retract" else "withdrawn",
                "target": copy.deepcopy(normalized_action["inputs"][0]),
                "protected_payload_retained": False,
            }
            if normalized_action["action"] in TERMINAL_ACTIONS
            else None
        ),
    }
    receipt["receipt_digest"] = sha256_hex(canonical_json(receipt))
    return validate_lineage_receipt(receipt)


def _observed_input_fingerprint(raw: Any) -> str:
    """Commit to rejected input bytes without retaining the rejected payload."""

    if isinstance(raw, (bytes, bytearray, memoryview)):
        return sha256_hex(bytes(raw))
    try:
        serialized = canonical_json(raw)
    except (TypeError, ValueError):
        try:
            serialized = json.dumps(
                raw,
                ensure_ascii=False,
                allow_nan=True,
                separators=(",", ":"),
                sort_keys=True,
                default=lambda value: (
                    {"$bytes": bytes(value).hex()}
                    if isinstance(value, (bytes, bytearray))
                    else {"$python_type": type(value).__name__}
                ),
            )
        except (TypeError, ValueError):
            serialized = repr(raw)
    try:
        return sha256_hex(serialized)
    except UnicodeEncodeError:
        # A Python mapping can contain an unpaired surrogate even though no
        # valid UTF-8 transport can. Escape that invalid scalar spelling so the
        # rejected mapping still receives a stable minimized fingerprint.
        escaped = json.dumps(
            raw,
            ensure_ascii=True,
            allow_nan=True,
            separators=(",", ":"),
            sort_keys=True,
            default=lambda value: {"$python_type": type(value).__name__},
        )
        return sha256_hex(escaped)


def _quarantine_identifier(value: Any, *, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or _OPAQUE_IDENTIFIER.fullmatch(value) is None
    ):
        return "unknown"
    return value


def _quarantine(raw: Any, reason: str, errors: Sequence[str]) -> Dict[str, Any]:
    item = raw if isinstance(raw, Mapping) else {}
    action = item.get("action") if isinstance(item.get("action"), Mapping) else {}
    receipt_digest = item.get("receipt_digest")
    return {
        "receipt_id": _quarantine_identifier(item.get("receipt_id"), maximum=512),
        "action_id": _quarantine_identifier(action.get("action_id"), maximum=512),
        "receipt_digest": (
            receipt_digest
            if isinstance(receipt_digest, str)
            and _HEX_64.fullmatch(receipt_digest) is not None
            else None
        ),
        "observed_input_fingerprint": _observed_input_fingerprint(raw),
        "reason": reason,
        "errors": sorted(set(str(error)[:256] for error in errors)),
    }


def _components(nodes: Set[str], edges: Iterable[Tuple[str, str]]) -> List[Set[str]]:
    adjacency = {node: set() for node in nodes}
    for left, right in edges:
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    result: List[Set[str]] = []
    remaining = set(adjacency)
    while remaining:
        seed = min(remaining)
        stack = [seed]
        component: Set[str] = set()
        while stack:
            current = stack.pop()
            if current in component:
                continue
            component.add(current)
            stack.extend(sorted(adjacency[current] - component, reverse=True))
        remaining -= component
        result.append(component)
    return sorted(result, key=lambda component: sorted(component))


def _cyclic_action_ids(receipts: Sequence[Mapping[str, Any]]) -> Set[str]:
    adjacency: Dict[str, Set[str]] = {}
    labelled_edges: List[Tuple[str, str, str]] = []
    for receipt in receipts:
        action = receipt["action"]
        if action["result"] is None or not (
            action["action"] in {"fork", "supersede"}
            or (action["action"] == "merge" and action["strategy"] == "explicit_synthesis")
        ):
            continue
        child = _ref_key(action["result"])
        for parent_ref in action["inputs"]:
            parent = _ref_key(parent_ref)
            adjacency.setdefault(parent, set()).add(child)
            adjacency.setdefault(child, set())
            labelled_edges.append((parent, child, action["action_id"]))

    def reachable(start: str, target: str) -> bool:
        pending = [start]
        visited: Set[str] = set()
        while pending:
            current = pending.pop()
            if current == target:
                return True
            if current in visited:
                continue
            visited.add(current)
            pending.extend(sorted(adjacency.get(current, set()) - visited, reverse=True))
        return False

    return {
        action_id
        for parent, child, action_id in labelled_edges
        if reachable(child, parent)
    }


def project_artifact_conflicts(
    receipts: Sequence[Mapping[str, Any]],
    *,
    available_artifacts: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """Build a permutation-invariant materialized view from lineage receipts."""

    normalized: List[Dict[str, Any]] = []
    quarantine: List[Dict[str, Any]] = []
    for raw in receipts:
        try:
            normalized.append(validate_lineage_receipt(raw))
        except ContractError as exc:
            quarantine.append(_quarantine(raw, "invalid_receipt", (exc.code, exc.path)))
        except Exception as exc:  # never expose exception text at this public boundary
            quarantine.append(_quarantine(raw, "invalid_receipt", (exc.__class__.__name__,)))

    collision_indexes: Set[int] = set()
    collision_errors: Dict[int, Set[str]] = {}
    by_receipt_id: Dict[str, List[int]] = {}
    by_action_id: Dict[str, List[int]] = {}
    for index, receipt in enumerate(normalized):
        by_receipt_id.setdefault(receipt["receipt_id"], []).append(index)
        by_action_id.setdefault(receipt["action"]["action_id"], []).append(index)
    for indexes in by_receipt_id.values():
        if len({normalized[index]["receipt_digest"] for index in indexes}) > 1:
            for index in indexes:
                collision_indexes.add(index)
                collision_errors.setdefault(index, set()).add("receipt_id_digest_collision")
    for indexes in by_action_id.values():
        identities = {
            (normalized[index]["action"]["request_digest"], normalized[index]["receipt_digest"])
            for index in indexes
        }
        if len(identities) > 1:
            for index in indexes:
                collision_indexes.add(index)
                collision_errors.setdefault(index, set()).add("action_id_digest_collision")

    accepted: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for index, receipt in sorted(
        enumerate(normalized),
        key=lambda pair: (pair[1]["action"]["action_id"], pair[1]["receipt_digest"]),
    ):
        if index in collision_indexes:
            quarantine.append(
                _quarantine(receipt, "transport_identity_collision", collision_errors[index])
            )
        elif receipt["receipt_digest"] not in seen:
            seen.add(receipt["receipt_digest"])
            accepted.append(receipt)

    cyclic_actions = _cyclic_action_ids(accepted)
    if cyclic_actions:
        for receipt in accepted:
            if receipt["action"]["action_id"] in cyclic_actions:
                quarantine.append(
                    _quarantine(receipt, "invalid_lineage_cycle", ("lineage_cycle",))
                )
        accepted = [
            receipt
            for receipt in accepted
            if receipt["action"]["action_id"] not in cyclic_actions
        ]

    actions = {receipt["action"]["action_id"]: receipt for receipt in accepted}
    invalid_actions: Set[str] = set()
    compensated_by: Dict[str, List[str]] = {}
    for receipt in accepted:
        action = receipt["action"]
        if action["action"] != "compensate":
            continue
        target = actions.get(action["compensates_action_id"])
        errors: List[str] = []
        if target is None:
            errors.append("compensation_target_missing")
        elif target["action"]["action"] in {"retract", "withdraw", "compensate"}:
            errors.append("compensation_target_terminal")
        elif target["origin_key"] != receipt["origin_key"]:
            errors.append("compensation_origin_key_mismatch")
        if errors:
            invalid_actions.add(action["action_id"])
            quarantine.append(_quarantine(receipt, "invalid_compensation", errors))
        else:
            compensated_by.setdefault(target["action"]["action_id"], []).append(action["action_id"])

    accepted = [
        receipt for receipt in accepted if receipt["action"]["action_id"] not in invalid_actions
    ]
    accepted.sort(key=lambda receipt: (receipt["action"]["action_id"], receipt["receipt_digest"]))

    # A result is owned by the exact key that signed its origin feed receipt.
    # Keep that origin proof even when the producing action is compensated: an
    # append-only compensation may make the production relation ineffective,
    # but it cannot erase a later terminal tombstone or indirectly resurrect
    # the terminal target.
    result_origins: Dict[str, Set[str]] = {}
    for receipt in accepted:
        result = receipt["action"]["result"]
        if result is not None:
            result_origins.setdefault(_ref_key(result), set()).add(receipt["origin_key"])
    for receipt in accepted:
        action = receipt["action"]
        if action["action"] not in TERMINAL_ACTIONS:
            continue
        target_key = _ref_key(action["inputs"][0])
        origins = result_origins.get(target_key, set())
        if origins != {receipt["origin_key"]}:
            invalid_actions.add(action["action_id"])
            quarantine.append(
                _quarantine(
                    receipt,
                    "terminal_origin_denied",
                    ("terminal_origin_unknown" if not origins else "terminal_origin_key_mismatch",),
                )
            )
    accepted = [
        receipt for receipt in accepted if receipt["action"]["action_id"] not in invalid_actions
    ]

    available_keys = {
        _ref_key(validate_artifact_ref(raw, "$.available_artifacts[%d]" % index))
        for index, raw in enumerate(available_artifacts)
    }
    produced_keys = {
        _ref_key(receipt["action"]["result"])
        for receipt in accepted
        if receipt["action"]["result"] is not None
    }
    referenced: Dict[str, Dict[str, Any]] = {}
    reference_roles: Dict[str, Set[str]] = {}
    for receipt in accepted:
        action = receipt["action"]
        for role, values in (
            ("input", action["inputs"]),
            ("expected_head", action["expected_heads"]),
            ("evidence", action["evidence_refs"]),
            ("governance", [action["governance_ref"]] if action["governance_ref"] else []),
        ):
            for ref in values:
                key = _ref_key(ref)
                referenced[key] = copy.deepcopy(ref)
                reference_roles.setdefault(key, set()).add(role)
    pending_refs = [
        {"ref": referenced[key], "roles": sorted(reference_roles[key])}
        for key in sorted(referenced)
        if key not in produced_keys and key not in available_keys
    ]
    available_artifact_refs = [
        copy.deepcopy(referenced[key])
        for key in sorted((set(referenced) & available_keys) - produced_keys)
    ]

    refs: Dict[str, Dict[str, Any]] = {}
    edges: Set[Tuple[str, str]] = set()
    epistemic_nodes: Set[str] = set()
    retracted: Dict[str, List[str]] = {}
    withdrawn: Dict[str, List[str]] = {}
    relations: List[Dict[str, Any]] = []
    supersessions: List[Dict[str, Any]] = []
    syntheses: List[Dict[str, Any]] = []
    for receipt in accepted:
        action = receipt["action"]
        for ref in action["inputs"] + action["expected_heads"] + action["evidence_refs"]:
            refs[_ref_key(ref)] = copy.deepcopy(ref)
        for optional in (action["result"], action["governance_ref"]):
            if optional is not None:
                refs[_ref_key(optional)] = copy.deepcopy(optional)
        action_id = action["action_id"]
        compensators = sorted(compensated_by.get(action_id, []))
        effective = not compensators
        relations.append(
            {
                "action_id": action_id,
                "action": action["action"],
                "strategy": action["strategy"],
                "inputs": copy.deepcopy(action["inputs"]),
                "result": copy.deepcopy(action["result"]),
                "scope": copy.deepcopy(action["scope"]),
                "effective": effective,
                "compensated_by": compensators,
            }
        )
        if not effective or action["action"] == "compensate":
            continue
        input_keys = [_ref_key(ref) for ref in action["inputs"]]
        result_key = _ref_key(action["result"]) if action["result"] is not None else None
        if action["action"] in {"fork", "merge", "supersede", "retract", "withdraw"}:
            epistemic_nodes.update(input_keys)
            if result_key is not None:
                epistemic_nodes.add(result_key)
        if action["action"] in {"fork", "merge"} and action["strategy"] != "presentation_mvr":
            for input_key in input_keys:
                edges.add(tuple(sorted((input_key, result_key))))
        if action["action"] == "supersede":
            supersessions.append(
                {
                    "action_id": action_id,
                    "inputs": copy.deepcopy(action["inputs"]),
                    "result": copy.deepcopy(action["result"]),
                    "scope": copy.deepcopy(action["scope"]),
                    "global_terminal": False,
                }
            )
        elif action["action"] == "merge" and action["strategy"] == "explicit_synthesis":
            syntheses.append(
                {
                    "action_id": action_id,
                    "inputs": copy.deepcopy(action["inputs"]),
                    "result": copy.deepcopy(action["result"]),
                    "epistemic_resolution": "explicit_synthesis_without_erasure",
                }
            )
        elif action["action"] == "retract":
            retracted.setdefault(input_keys[0], []).append(action_id)
        elif action["action"] == "withdraw":
            withdrawn.setdefault(input_keys[0], []).append(action_id)

    # Exact identity/version variants join the same conflict component without
    # selecting a digest winner.
    variants: Dict[Tuple[str, str, Any], List[str]] = {}
    for key, ref in refs.items():
        variants.setdefault((ref["artifact_kind"], ref["artifact_id"], ref["version"]), []).append(key)
    variant_nodes: Set[str] = set()
    for keys in variants.values():
        if len(keys) > 1:
            variant_nodes.update(keys)
            epistemic_nodes.update(keys)
            anchor = min(keys)
            for key in keys:
                edges.add(tuple(sorted((anchor, key))))

    artifacts: List[Dict[str, Any]] = []
    inactive = set(retracted) | set(withdrawn)
    for key in sorted(refs):
        if key in withdrawn:
            lifecycle = "withdrawn"
            terminal_ids = sorted(set(withdrawn[key]) | set(retracted.get(key, [])))
        elif key in retracted:
            lifecycle = "retracted"
            terminal_ids = sorted(retracted[key])
        else:
            lifecycle = "active"
            terminal_ids = []
        artifacts.append(
            {"ref": copy.deepcopy(refs[key]), "lifecycle": lifecycle, "terminal_action_ids": terminal_ids}
        )

    conflicts: List[Dict[str, Any]] = []
    for component in _components(epistemic_nodes, edges):
        active = sorted(component - inactive)
        reasons: Set[str] = set()
        if len(component & variant_nodes) > 1:
            reasons.add("identity_version_variants")
        branch_actions = [
            relation
            for relation in relations
            if relation["effective"]
            and (
                relation["action"] == "fork"
                or (
                    relation["action"] == "merge"
                    and relation["strategy"] == "explicit_synthesis"
                )
            )
            and relation["result"] is not None
            and _ref_key(relation["result"]) in component
        ]
        if len(active) > 1 and branch_actions:
            reasons.add("coexisting_epistemic_branches")
        if reasons:
            keys = sorted(component)
            conflicts.append(
                {
                    "conflict_id": "urn:hapa:language:conflict:" + sha256_hex(canonical_json(keys)),
                    "artifact_refs": [copy.deepcopy(refs[key]) for key in keys],
                    "active_heads": [copy.deepcopy(refs[key]) for key in active],
                    "reasons": sorted(reasons),
                    "settled": False,
                }
            )

    presentation_values: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    for receipt in accepted:
        action = receipt["action"]
        if (
            action["action"] != "merge"
            or action["strategy"] != "presentation_mvr"
            or compensated_by.get(action["action_id"])
        ):
            continue
        for field, value in action["presentation"].items():
            key = (action["card_id"], action["card_version"], field)
            presentation_values.setdefault(key, []).append(
                {
                    "value": copy.deepcopy(value),
                    "action_id": action["action_id"],
                    "origin_key": receipt["origin_key"],
                }
            )
    presentation_registers: List[Dict[str, Any]] = []
    for key in sorted(presentation_values):
        unique = {canonical_json(value): value for value in presentation_values[key]}
        presentation_registers.append(
            {
                "card_id": key[0],
                "card_version": key[1],
                "field": "presentation." + key[2],
                "strategy": "multi_value_register",
                "values": [unique[digest] for digest in sorted(unique)],
                "epistemic_resolution": "none",
            }
        )

    # Inputs are sets of signed facts. Repeating an identical invalid fact must
    # not change the quarantine view, projection identity, or digest.
    quarantine = list({canonical_json(item): item for item in quarantine}.values())
    quarantine.sort(
        key=lambda item: (
            item["receipt_id"],
            item["action_id"],
            item["reason"],
            item.get("receipt_digest") or "",
            item["observed_input_fingerprint"],
            canonical_json(item["errors"]),
        )
    )
    relations.sort(key=lambda relation: (relation["action_id"], canonical_json(relation)))
    supersessions.sort(key=lambda value: (value["action_id"], canonical_json(value)))
    syntheses.sort(key=lambda value: (value["action_id"], canonical_json(value)))
    conflicts.sort(key=lambda value: value["conflict_id"])
    seed = {
        "receipt_digests": [receipt["receipt_digest"] for receipt in accepted],
        "available_artifact_refs": [_ref_key(ref) for ref in available_artifact_refs],
        "quarantine": quarantine,
    }
    projection: Dict[str, Any] = {
        "schema_version": CONFLICT_PROJECTION_SCHEMA,
        "projection_id": _PROJECTION_ID_PREFIX + sha256_hex(canonical_json(seed)),
        "merge_policy": {
            "knowledge": "set_union_no_last_write_wins",
            "presentation": "multi_value_register_allowlist",
            "epistemic_resolution": "explicit_actions_only",
        },
        "receipts": copy.deepcopy(accepted),
        "artifacts": artifacts,
        "relations": relations,
        "conflicts": conflicts,
        "syntheses": syntheses,
        "supersessions": supersessions,
        "presentation_registers": presentation_registers,
        "available_artifact_refs": available_artifact_refs,
        "pending_refs": pending_refs,
        "quarantine": quarantine,
    }
    projection["projection_digest"] = sha256_hex(canonical_json(projection))
    return projection


def validate_conflict_projection(
    value: Any,
    path: str = "$",
    *,
    source_receipts: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    fields = {
        "schema_version",
        "projection_id",
        "merge_policy",
        "receipts",
        "artifacts",
        "relations",
        "conflicts",
        "syntheses",
        "supersessions",
        "presentation_registers",
        "available_artifact_refs",
        "pending_refs",
        "quarantine",
        "projection_digest",
    }
    item = _exact(value, fields, path)
    if item["schema_version"] != CONFLICT_PROJECTION_SCHEMA:
        fail("schema_version", path + ".schema_version", "unsupported conflict projection")
    projection_id = require_string(item["projection_id"], path + ".projection_id")
    if (
        not projection_id.startswith(_PROJECTION_ID_PREFIX)
        or _HEX_64.fullmatch(projection_id[len(_PROJECTION_ID_PREFIX) :]) is None
    ):
        fail("projection_id", path + ".projection_id", "must be a Hapa conflict projection identifier")
    receipts = [
        validate_lineage_receipt(raw, "%s.receipts[%d]" % (path, index))
        for index, raw in enumerate(require_list(item["receipts"], path + ".receipts"))
    ]
    available_artifact_refs = _refs(
        item["available_artifact_refs"], path + ".available_artifact_refs"
    )
    for name in (
        "artifacts",
        "relations",
        "conflicts",
        "syntheses",
        "supersessions",
        "presentation_registers",
        "pending_refs",
    ):
        require_list(item[name], path + "." + name)
    quarantine: List[Dict[str, Any]] = []
    for index, raw in enumerate(require_list(item["quarantine"], path + ".quarantine")):
        item_path = "%s.quarantine[%d]" % (path, index)
        entry = _exact(
            raw,
            {
                "receipt_id",
                "action_id",
                "receipt_digest",
                "observed_input_fingerprint",
                "reason",
                "errors",
            },
            item_path,
        )
        receipt_digest = entry["receipt_digest"]
        if receipt_digest is not None:
            receipt_digest = _hex(receipt_digest, item_path + ".receipt_digest")
        errors = [
            _bounded_public_label(
                error,
                "%s.errors[%d]" % (item_path, error_index),
                maximum=256,
            )
            for error_index, error in enumerate(
                require_unique_strings(entry["errors"], item_path + ".errors")
            )
        ]
        quarantine.append(
            {
                "receipt_id": _bounded_opaque_identifier(
                    entry["receipt_id"], item_path + ".receipt_id", maximum=512
                ),
                "action_id": _bounded_opaque_identifier(
                    entry["action_id"], item_path + ".action_id", maximum=512
                ),
                "receipt_digest": receipt_digest,
                "observed_input_fingerprint": _hex(
                    entry["observed_input_fingerprint"],
                    item_path + ".observed_input_fingerprint",
                ),
                "reason": _reason(entry["reason"], item_path + ".reason"),
                "errors": sorted(errors),
            }
        )
    quarantine = sorted(
        {canonical_json(entry): entry for entry in quarantine}.values(),
        key=lambda entry: (
            entry["receipt_id"],
            entry["action_id"],
            entry["reason"],
            entry.get("receipt_digest") or "",
            entry["observed_input_fingerprint"],
            canonical_json(entry["errors"]),
        ),
    )
    if canonical_json(quarantine) != canonical_json(item["quarantine"]):
        fail("projection_order", path + ".quarantine", "must be a sorted set")
    policy = _exact(
        item["merge_policy"],
        {"knowledge", "presentation", "epistemic_resolution"},
        path + ".merge_policy",
    )
    if dict(policy) != {
        "knowledge": "set_union_no_last_write_wins",
        "presentation": "multi_value_register_allowlist",
        "epistemic_resolution": "explicit_actions_only",
    }:
        fail("merge_policy", path + ".merge_policy", "must retain the Hapa conflict policy")
    normalized = copy.deepcopy(dict(item))
    normalized["receipts"] = receipts
    normalized["available_artifact_refs"] = available_artifact_refs
    normalized["quarantine"] = quarantine
    normalized["projection_digest"] = _hex(
        item["projection_digest"], path + ".projection_digest"
    )

    # Rejected payloads never enter the portable projection.  Therefore a
    # quarantined view is only verifiable against the exact out-of-band source
    # receipt set that produced its minimized commitments.
    if quarantine and source_receipts is None:
        fail(
            "quarantine_basis_required",
            path + ".quarantine",
            "non-empty quarantine requires exact caller-supplied source_receipts",
        )
    basis = receipts if source_receipts is None else source_receipts
    derived = project_artifact_conflicts(
        basis, available_artifacts=available_artifact_refs
    )
    if canonical_json(normalized) != canonical_json(derived):
        fail(
            "projection_derivation",
            path,
            "does not exactly match the deterministic source-receipt projection",
        )
    return copy.deepcopy(derived)


__all__ = [
    "CONFLICT_PROJECTION_SCHEMA",
    "LINEAGE_ACTIONS",
    "LINEAGE_ACTION_SCHEMA",
    "LINEAGE_AGGREGATE_TYPE",
    "LINEAGE_EVENT_TYPE",
    "LINEAGE_PAYLOAD_KIND",
    "LINEAGE_RECEIPT_SCHEMA",
    "MERGE_STRATEGIES",
    "OPAQUE_IDENTIFIER_PATTERN",
    "PRESENTATION_FIELDS",
    "PUBLIC_IDENTIFIER_PATTERN",
    "TERMINAL_ACTIONS",
    "create_lineage_action",
    "create_lineage_receipt",
    "project_artifact_conflicts",
    "validate_artifact_ref",
    "validate_conflict_projection",
    "validate_lineage_action",
    "validate_lineage_receipt",
]
