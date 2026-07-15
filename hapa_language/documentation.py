"""Closed, digest-verified documentation asset registry."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Mapping, Tuple

from .constants import asset_root


MANIFEST_SCHEMA = "hapa.language.documentation-manifest.v1"
MANIFEST_NAME = "documentation-manifest.json"
TOP_LEVEL_FIELDS = {"schema_version", "reviewed_on", "entries"}
ENTRY_FIELDS = {
    "id",
    "title",
    "kind",
    "category",
    "status",
    "source_path",
    "request_path",
    "media_type",
    "sha256",
    "reviewed_on",
    "evidence_class",
    "summary",
}
KINDS = {"document", "evidence", "media", "schema"}
CATEGORIES = {
    "api_cli",
    "audit",
    "contributor",
    "curator",
    "developer",
    "learning",
    "operations",
    "product",
    "security",
    "sync",
    "user",
}
STATUSES = {"current", "historical_evidence", "reference"}
EVIDENCE_CLASSES = {
    "dated_audit_evidence",
    "implementation_reference",
    "machine_contract",
    "normative_contract",
    "visual_audit_evidence",
}
MEDIA_TYPES = {
    ".json": "application/json; charset=utf-8",
    ".jsonld": "application/ld+json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".png": "image/png",
}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class DocumentationError(ValueError):
    """The installed documentation registry or one of its assets is unsafe."""


def _safe_path(value: Any) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise DocumentationError("documentation path is invalid")
    selected = PurePosixPath(value)
    if selected.is_absolute() or any(part in {"", ".", ".."} for part in selected.parts):
        raise DocumentationError("documentation path is invalid")
    if selected.parts[0] not in {"docs", "schemas"}:
        raise DocumentationError("documentation path is outside the closed roots")
    return selected


def _asset_file(source_path: PurePosixPath) -> Path:
    root = asset_root(source_path.parts[0])
    selected = root.joinpath(*source_path.parts[1:])
    try:
        relative = selected.relative_to(root)
    except ValueError as exc:
        raise DocumentationError("documentation path is outside the closed roots") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise DocumentationError("documentation asset is unsafe")
    if not selected.is_file():
        raise DocumentationError("documentation asset is unavailable")
    return selected


def load_documentation_manifest(*, verify_assets: bool = True) -> Dict[str, Any]:
    """Load the exact installed manifest and reject unknown or changed members."""

    manifest_path = asset_root("docs") / MANIFEST_NAME
    try:
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise OSError("manifest unavailable")
        raw = manifest_path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DocumentationError("documentation manifest is unavailable") from exc
    if not isinstance(value, dict) or set(value) != TOP_LEVEL_FIELDS:
        raise DocumentationError("documentation manifest fields are invalid")
    if value.get("schema_version") != MANIFEST_SCHEMA or not _DATE.fullmatch(str(value.get("reviewed_on", ""))):
        raise DocumentationError("documentation manifest identity is invalid")
    entries = value.get("entries")
    if not isinstance(entries, list) or not entries:
        raise DocumentationError("documentation manifest entries are invalid")
    ids = set()
    requests = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
            raise DocumentationError("documentation entry fields are invalid")
        source_path = _safe_path(entry.get("source_path"))
        request_path = entry.get("request_path")
        if request_path != "/" + source_path.as_posix() or request_path in requests:
            raise DocumentationError("documentation request path is invalid")
        if not isinstance(entry.get("id"), str) or not entry["id"] or entry["id"] in ids:
            raise DocumentationError("documentation entry id is invalid")
        if entry.get("kind") not in KINDS or entry.get("category") not in CATEGORIES:
            raise DocumentationError("documentation entry classification is invalid")
        if entry.get("status") not in STATUSES or entry.get("evidence_class") not in EVIDENCE_CLASSES:
            raise DocumentationError("documentation entry status is invalid")
        if not _DATE.fullmatch(str(entry.get("reviewed_on", ""))):
            raise DocumentationError("documentation entry review date is invalid")
        expected_media = MEDIA_TYPES.get(source_path.suffix)
        if expected_media is None or entry.get("media_type") != expected_media:
            raise DocumentationError("documentation media type is invalid")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise DocumentationError("documentation digest is invalid")
        if not all(isinstance(entry.get(field), str) and entry[field].strip() for field in ("title", "summary")):
            raise DocumentationError("documentation entry copy is invalid")
        if verify_assets:
            encoded = _asset_file(source_path).read_bytes()
            if hashlib.sha256(encoded).hexdigest() != digest:
                raise DocumentationError("documentation asset digest does not match the manifest")
        ids.add(entry["id"])
        requests.add(request_path)
    return value


def documentation_asset(path: str) -> Tuple[bytes, str]:
    """Return one allowlisted asset; non-members are indistinguishable from absence."""

    selected = "/docs/README.md" if path == "/docs" else path
    if selected == "/docs/manifest.json":
        manifest_path = asset_root("docs") / MANIFEST_NAME
        load_documentation_manifest(verify_assets=True)
        return manifest_path.read_bytes(), "application/json; charset=utf-8"
    manifest = load_documentation_manifest(verify_assets=False)
    entry = next((row for row in manifest["entries"] if row["request_path"] == selected), None)
    if entry is None:
        raise KeyError(path)
    encoded = _asset_file(_safe_path(entry["source_path"])).read_bytes()
    if hashlib.sha256(encoded).hexdigest() != entry["sha256"]:
        raise DocumentationError("documentation asset digest does not match the manifest")
    return encoded, entry["media_type"]
