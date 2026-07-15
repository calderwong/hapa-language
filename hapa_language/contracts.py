"""Small, dependency-free contract primitives used by every Hapa Language surface.

The validators intentionally return deep-copied, normalized dictionaries.  Callers
may therefore persist or project the returned value without losing forward-compatible
extension data supplied by another peer.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set
from urllib.parse import quote, unquote, urlparse


SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
KIND_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
EXTENSION_RE = re.compile(r"^(?:x-[a-z0-9][a-z0-9._-]*|[a-z0-9]+(?:\.[a-z0-9-]+)+)$")
GLOBAL_SCHEME = "hapa"
GLOBAL_AUTHORITY = "hapa.language"

EXTERNAL_MAPPING_TYPES = frozenset(
    {
        "exact",
        "close",
        "overlapping",
        "broader",
        "narrower",
        "derivational",
        "analogous",
        "disputed",
        "non_equivalent",
        "untranslatable",
    }
)


class ContractError(ValueError):
    """A stable, machine-readable contract failure."""

    def __init__(self, code: str, path: str, message: str) -> None:
        self.code = code
        self.path = path
        self.message = message
        super().__init__(f"{code} at {path}: {message}")

    def as_dict(self) -> Dict[str, str]:
        return {"code": self.code, "path": self.path, "message": self.message}


def fail(code: str, path: str, message: str) -> None:
    raise ContractError(code, path, message)


def require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        fail("type", path, "must be an object")
    return value


def require_list(value: Any, path: str) -> List[Any]:
    if not isinstance(value, list):
        fail("type", path, "must be an array")
    return value


def require_string(value: Any, path: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str) or (nonempty and not value.strip()):
        fail("type", path, "must be a non-empty string" if nonempty else "must be a string")
    return value


def require_number(value: Any, path: str, minimum: float = 0.0, maximum: float = 1.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail("type", path, "must be a number")
    number = float(value)
    if number < minimum or number > maximum:
        fail("range", path, f"must be between {minimum} and {maximum}")
    return number


def require_fields(value: Mapping[str, Any], required: Iterable[str], path: str) -> None:
    missing = sorted(set(required) - set(value))
    if missing:
        fail("required", path, "missing fields: " + ", ".join(missing))


def reject_unknown_fields(
    value: Mapping[str, Any], allowed: Iterable[str], path: str, *, allow_extensions: bool = True
) -> None:
    unknown = set(value) - set(allowed)
    if allow_extensions:
        unknown.discard("extensions")
    if unknown:
        fail("unknown_field", path, "unknown fields: " + ", ".join(sorted(unknown)))


def require_unique_strings(value: Any, path: str, *, allow_empty: bool = True) -> List[str]:
    items = require_list(value, path)
    result = [require_string(item, f"{path}[{index}]") for index, item in enumerate(items)]
    if not allow_empty and not result:
        fail("min_items", path, "must contain at least one item")
    if len(result) != len(set(result)):
        fail("unique", path, "must not contain duplicate values")
    return result


def validate_extensions(value: Any, path: str = "$.extensions") -> Dict[str, Any]:
    extensions = require_mapping(value, path)
    for key in extensions:
        if not isinstance(key, str) or not EXTENSION_RE.fullmatch(key):
            fail("extension_namespace", f"{path}.{key}", "must use x-* or a reverse-DNS namespace")
    try:
        json.dumps(extensions, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        fail("extension_json", path, f"must contain only finite JSON values: {exc}")
    return copy.deepcopy(dict(extensions))


def make_global_id(entity_kind: str, native_id: str) -> str:
    if not KIND_RE.fullmatch(entity_kind):
        fail("entity_kind", "$.entity_kind", "must be lower snake case")
    try:
        canonical_native = str(uuid.UUID(native_id))
    except (ValueError, AttributeError, TypeError):
        fail("native_id", "$.native_id", "must be a canonical UUID")
    if canonical_native != native_id:
        fail("native_id", "$.native_id", "must use lowercase canonical UUID form")
    return f"hapa://{GLOBAL_AUTHORITY}/{entity_kind}/{quote(native_id, safe='')}"


def parse_global_id(global_id: str) -> Dict[str, str]:
    require_string(global_id, "$.global_id")
    parsed = urlparse(global_id)
    parts = parsed.path.strip("/").split("/")
    if (
        parsed.scheme != GLOBAL_SCHEME
        or parsed.netloc != GLOBAL_AUTHORITY
        or parsed.params
        or parsed.query
        or parsed.fragment
        or len(parts) != 2
    ):
        fail("global_id", "$.global_id", "must be a canonical hapa://hapa.language/<kind>/<uuid> URI")
    kind, encoded_native = parts
    native_id = unquote(encoded_native)
    expected = make_global_id(kind, native_id)
    if expected != global_id:
        fail("global_id", "$.global_id", "must use canonical encoding")
    return {"entity_kind": kind, "native_id": native_id}


def validate_version_ref(value: Any, path: str) -> Dict[str, str]:
    item = require_mapping(value, path)
    require_fields(item, {"global_id", "version"}, path)
    reject_unknown_fields(item, {"global_id", "version"}, path, allow_extensions=False)
    global_id = require_string(item["global_id"], f"{path}.global_id")
    parse_global_id(global_id)
    version = require_string(item["version"], f"{path}.version")
    if not SEMVER_RE.fullmatch(version):
        fail("semver", f"{path}.version", "must be semantic version syntax")
    return {"global_id": global_id, "version": version}


def validate_identity(value: Any, path: str = "$") -> Dict[str, Any]:
    item = require_mapping(value, path)
    allowed = {
        "native_id",
        "global_id",
        "entity_kind",
        "version",
        "ancestry",
        "lifecycle",
        "extensions",
    }
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)

    kind = require_string(item["entity_kind"], f"{path}.entity_kind")
    native_id = require_string(item["native_id"], f"{path}.native_id")
    global_id = require_string(item["global_id"], f"{path}.global_id")
    if global_id != make_global_id(kind, native_id):
        fail("identity_mismatch", f"{path}.global_id", "does not reversibly encode entity_kind and native_id")

    version = require_string(item["version"], f"{path}.version")
    if not SEMVER_RE.fullmatch(version):
        fail("semver", f"{path}.version", "must be semantic version syntax")

    ancestry = require_mapping(item["ancestry"], f"{path}.ancestry")
    ancestry_allowed = {"parents", "forked_from", "supersedes", "deprecated_by"}
    require_fields(ancestry, ancestry_allowed, f"{path}.ancestry")
    reject_unknown_fields(ancestry, ancestry_allowed, f"{path}.ancestry", allow_extensions=False)
    parents = [
        validate_version_ref(parent, f"{path}.ancestry.parents[{index}]")
        for index, parent in enumerate(require_list(ancestry["parents"], f"{path}.ancestry.parents"))
    ]
    pair_keys = [(parent["global_id"], parent["version"]) for parent in parents]
    if len(pair_keys) != len(set(pair_keys)):
        fail("unique", f"{path}.ancestry.parents", "must not repeat a version reference")

    normalized_ancestry: Dict[str, Any] = {"parents": parents}
    for relation in ("forked_from", "supersedes", "deprecated_by"):
        ref = ancestry[relation]
        normalized_ancestry[relation] = None if ref is None else validate_version_ref(ref, f"{path}.ancestry.{relation}")
    for relation, ref in [("parent", p) for p in parents] + [
        (name, normalized_ancestry[name]) for name in ("forked_from", "supersedes", "deprecated_by")
    ]:
        if ref and ref["global_id"] == global_id and ref["version"] == version:
            fail("ancestry_cycle", f"{path}.ancestry", f"{relation} cannot reference this same version")

    lifecycle = require_string(item["lifecycle"], f"{path}.lifecycle")
    if lifecycle not in {"active", "deprecated", "retracted", "tombstoned"}:
        fail("enum", f"{path}.lifecycle", "has an unsupported lifecycle")
    extensions = validate_extensions(item["extensions"], f"{path}.extensions")
    return {
        "native_id": native_id,
        "global_id": global_id,
        "entity_kind": kind,
        "version": version,
        "ancestry": normalized_ancestry,
        "lifecycle": lifecycle,
        "extensions": extensions,
    }


def validate_external_mapping(value: Any, path: str = "$") -> Dict[str, Any]:
    item = require_mapping(value, path)
    allowed = {"system", "external_id", "mapping_type", "evidence_ids", "scope", "extensions"}
    require_fields(item, allowed, path)
    reject_unknown_fields(item, allowed, path)
    mapping_type = require_string(item["mapping_type"], f"{path}.mapping_type")
    if mapping_type not in EXTERNAL_MAPPING_TYPES:
        fail("mapping_type", f"{path}.mapping_type", "must preserve the documented mapping taxonomy")
    return {
        "system": require_string(item["system"], f"{path}.system"),
        "external_id": require_string(item["external_id"], f"{path}.external_id"),
        "mapping_type": mapping_type,
        "evidence_ids": require_unique_strings(item["evidence_ids"], f"{path}.evidence_ids"),
        "scope": copy.deepcopy(dict(require_mapping(item["scope"], f"{path}.scope"))),
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def identity_fixture(entity_kind: str, native_id: str, version: str = "1.0.0") -> Dict[str, Any]:
    """Build a deterministic envelope when callers supply a deterministic UUID."""

    return {
        "native_id": native_id,
        "global_id": make_global_id(entity_kind, native_id),
        "entity_kind": entity_kind,
        "version": version,
        "ancestry": {"parents": [], "forked_from": None, "supersedes": None, "deprecated_by": None},
        "lifecycle": "active",
        "extensions": {},
    }
