"""Pure verification helpers for the retained Wiktextract toolchain.

This module never installs, extracts, downloads, or mutates application state.
It validates checkout custody and canonicalizes already-produced JSON Lines
while preserving edition-specific schemas.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Sequence, Tuple, Union

from .events import canonical_json


CORE_EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
TOOLCHAIN_INVENTORY_SCHEMA = "hapa.language.wiktextract-artifact-inventory.v1"
SHA256_LENGTH = 64


class WiktextractToolchainError(ValueError):
    """Typed, stable failure at the toolchain verification boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise WiktextractToolchainError(code, message)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonicalize_wiktextract_jsonl(
    raw: Union[str, bytes],
    edition: str,
    *,
    max_input_bytes: int = 67_108_864,
) -> Dict[str, Any]:
    """Canonicalize one bounded output while enforcing entry-language scope.

    Japanese at the retained upstream pin ignores ``--language-code``.  The
    same postcondition is therefore applied to every edition: a record is
    eligible only when its own ``lang_code`` exactly matches the edition.
    Rejected records are counted and hashed rather than silently discarded.
    Record order is preserved so an upstream ordering drift remains visible.
    """

    if edition not in CORE_EDITIONS:
        _fail("wiktextract_edition_unsupported", "edition is not in the core-six lock")
    encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
    if not isinstance(encoded, bytes):
        _fail("wiktextract_output_type", "raw output must be UTF-8 text or bytes")
    if len(encoded) > max_input_bytes:
        _fail("wiktextract_output_limit", "raw output exceeds the configured byte cap")
    try:
        text = encoded.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WiktextractToolchainError(
            "wiktextract_output_encoding", "raw output is not valid UTF-8"
        ) from exc

    eligible: List[Mapping[str, Any]] = []
    rejected_digests: List[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WiktextractToolchainError(
                "wiktextract_output_json",
                "raw output line %d is not valid JSON" % line_number,
            ) from exc
        if not isinstance(value, dict):
            _fail("wiktextract_output_record", "every JSON line must be an object")
        if not isinstance(value.get("word"), str) or not value["word"]:
            _fail("wiktextract_output_record", "every record must have a word")
        lang_code = value.get("lang_code")
        if not isinstance(lang_code, str) or not lang_code:
            _fail("wiktextract_output_record", "every record must have a lang_code")
        if lang_code != edition:
            rejected_digests.append(_sha256(canonical_json(value).encode("utf-8")))
            continue
        eligible.append(value)

    if not eligible:
        _fail(
            "wiktextract_output_no_eligible_records",
            "output contains no record whose lang_code matches the edition",
        )
    canonical_lines = [canonical_json(value) for value in eligible]
    canonical_bytes = ("\n".join(canonical_lines) + "\n").encode("utf-8")
    keysets = sorted({tuple(sorted(value)) for value in eligible})
    return {
        "edition": edition,
        "canonical_bytes": canonical_bytes,
        "canonical_sha256": _sha256(canonical_bytes),
        "eligible_record_count": len(eligible),
        "rejected_record_count": len(rejected_digests),
        "rejected_record_sha256": rejected_digests,
        "top_level_keysets": [list(keys) for keys in keysets],
    }


def _safe_relative_path(value: Any) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        _fail("wiktextract_inventory_path", "artifact path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        _fail("wiktextract_inventory_path", "artifact path escapes the toolchain root")
    return path


def inventory_digest(entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the canonical digest of the exact artifact rows."""

    return _sha256(canonical_json(list(entries)).encode("utf-8"))


def verify_wiktextract_artifact_inventory(
    toolchain_root: Path,
    *,
    expected_manifest_sha256: str = "",
) -> Dict[str, Any]:
    """Verify every retained toolchain byte and reject missing/extra files."""

    root = Path(toolchain_root)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        _fail("wiktextract_inventory_missing", "toolchain manifest is unavailable")
    manifest_raw = manifest_path.read_bytes()
    manifest_sha256 = _sha256(manifest_raw)
    if expected_manifest_sha256 and manifest_sha256 != expected_manifest_sha256:
        _fail("wiktextract_inventory_manifest_tamper", "toolchain manifest digest differs")
    try:
        value = json.loads(manifest_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WiktextractToolchainError(
            "wiktextract_inventory_json", "toolchain manifest is invalid"
        ) from exc
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "sealed_at",
        "entries",
        "inventory_sha256",
    }:
        _fail("wiktextract_inventory_fields", "toolchain manifest fields are not closed")
    entries = value["entries"]
    if value["schema_version"] != TOOLCHAIN_INVENTORY_SCHEMA or not isinstance(
        entries, list
    ):
        _fail("wiktextract_inventory_schema", "toolchain inventory schema is invalid")
    if value["inventory_sha256"] != inventory_digest(entries):
        _fail("wiktextract_inventory_digest", "toolchain inventory digest differs")

    expected_paths = set()
    role_counts: Dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {
            "path",
            "role",
            "bytes",
            "sha256",
        }:
            _fail("wiktextract_inventory_entry", "artifact row fields are not closed")
        relative = _safe_relative_path(entry["path"])
        relative_text = relative.as_posix()
        if relative_text in expected_paths:
            _fail("wiktextract_inventory_duplicate", "artifact path is duplicated")
        expected_paths.add(relative_text)
        path = root.joinpath(*relative.parts)
        if not path.is_file() or path.is_symlink():
            _fail("wiktextract_inventory_artifact_missing", "artifact is missing or unsafe")
        raw = path.read_bytes()
        if (
            not isinstance(entry["bytes"], int)
            or isinstance(entry["bytes"], bool)
            or entry["bytes"] != len(raw)
        ):
            _fail("wiktextract_inventory_size", "artifact byte length differs")
        if (
            not isinstance(entry["sha256"], str)
            or len(entry["sha256"]) != SHA256_LENGTH
            or entry["sha256"] != _sha256(raw)
        ):
            _fail("wiktextract_inventory_artifact_tamper", "artifact digest differs")
        role = entry["role"]
        if not isinstance(role, str) or not role:
            _fail("wiktextract_inventory_role", "artifact role is invalid")
        role_counts[role] = role_counts.get(role, 0) + 1

    observed_paths = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path != manifest_path
    }
    if observed_paths != expected_paths:
        _fail("wiktextract_inventory_closure", "toolchain contains missing or extra files")
    return {
        "ok": True,
        "manifest_sha256": manifest_sha256,
        "inventory_sha256": value["inventory_sha256"],
        "artifact_count": len(entries),
        "role_counts": dict(sorted(role_counts.items())),
        "read_only": True,
        "network_used": False,
        "state_mutated": False,
    }


def runtime_identity_compatible(
    observed: Mapping[str, str], expected: Mapping[str, str]
) -> Tuple[bool, List[str]]:
    """Compare an observed interpreter to the exact retained identity."""

    mismatches = [
        key for key in sorted(expected) if observed.get(key) != expected.get(key)
    ]
    return not mismatches, mismatches
