#!/usr/bin/env python3
"""Build the deterministic closed documentation registry."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REVIEWED_ON = "2026-07-15"
API_CLI = {"API.md", "CLI.md"}
CONTRIBUTOR = {"CONTRIBUTING.md", "CONTRIBUTION_STUDIO_UI.md", "SOURCE_REVIEW.md"}
CURATOR = {"CONTENT_AUDIT.md", "CURATOR_GUIDE.md", "GOVERNANCE.md", "CONFLICTS_AND_LINEAGE.md"}
DEVELOPER = {"ARCHITECTURE.md", "DATA_AND_CARD_MODEL.md", "DOCUMENTATION_SUITE.md", "FEATURE_PARITY.md", "GOLDEN_FIXTURES.md", "TESTING.md"}
LEARNING = {"CONCEPT_PORTFOLIO.md", "GESTURE_TIMELINE.md", "LEARNING_INTELLIGENCE.md", "LESSON_ENGINE.md", "LESSON_PLAYER_UI.md", "PRACTICE_EVIDENCE.md", "RECOMMENDATIONS.md", "TRANSFER_TRAJECTORIES.md", "VOICE_PRONUNCIATION.md"}
OPERATIONS = {"BACKUP_RECOVERY.md", "LIMITATIONS.md", "OFFLINE_RECOVERY.md", "OPERATIONS.md", "PACKAGING_AND_LIFECYCLE.md", "PERFORMANCE.md"}
SECURITY = {"DESIGN_AUDIT.md", "ONBOARDING.md", "PRIVACY.md", "PUBLICATION_BOUNDARY.md", "SECURITY.md", "THREAT_AND_ASSUMPTION_REGISTER.md"}
SYNC = {"CARD_PLANE.md", "HAPA_CONNECTIVITY.md", "HYPERCORE_ADAPTER.md", "PEER_SYNC.md"}
USER = {"README.md", "LIBRARY_GRAPH_UI.md", "USER_GUIDE.md"}


def category(path: Path) -> str:
    if "audits" in path.parts:
        return "audit"
    if path.parts[0] == "schemas":
        return "developer"
    name = path.name
    for value, names in (
        ("api_cli", API_CLI), ("contributor", CONTRIBUTOR), ("curator", CURATOR),
        ("developer", DEVELOPER), ("learning", LEARNING), ("operations", OPERATIONS),
        ("security", SECURITY), ("sync", SYNC), ("user", USER),
    ):
        if name in names:
            return value
    if "adr" in path.parts:
        return "developer"
    return "product"


def title_and_summary(path: Path) -> tuple[str, str]:
    if path.suffix != ".md":
        label = path.stem.replace("-", " ").replace("_", " ").strip().title()
        return label, "Machine-readable evidence or contract distributed with the application."
    text = (ROOT / path).read_text(encoding="utf-8")
    title = next((line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#")), path.stem)
    paragraphs = re.split(r"\n\s*\n", text)
    summary = next((re.sub(r"\s+", " ", item).strip() for item in paragraphs if item.strip() and not item.lstrip().startswith(("#", "```", "|", "- "))), "Human-readable Hapa Language contract.")
    return title[:180], summary[:280]


def entry(path: Path) -> dict:
    source = path.as_posix()
    encoded = (ROOT / path).read_bytes()
    if path.parts[0] == "schemas":
        kind, status, evidence = "schema", "reference", "machine_contract"
    elif path.suffix == ".png":
        kind, status, evidence = "media", "historical_evidence", "visual_audit_evidence"
    elif "audits" in path.parts:
        kind, status, evidence = "evidence", "historical_evidence", "dated_audit_evidence"
    else:
        kind, status, evidence = "document", "current", "normative_contract"
    media = {
        ".md": "text/markdown; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".jsonld": "application/ld+json; charset=utf-8",
        ".png": "image/png",
    }[path.suffix]
    title, summary = title_and_summary(path)
    return {
        "id": re.sub(r"[^a-z0-9]+", ".", source.lower()).strip("."),
        "title": title,
        "kind": kind,
        "category": category(path),
        "status": status,
        "source_path": source,
        "request_path": "/" + source,
        "media_type": media,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "reviewed_on": REVIEWED_ON,
        "evidence_class": evidence,
        "summary": summary,
    }


def main() -> None:
    paths = sorted(
        [path.relative_to(ROOT) for path in (ROOT / "docs").rglob("*") if path.is_file() and path.name != "documentation-manifest.json" and path.suffix in {".md", ".json", ".png"}]
        + [path.relative_to(ROOT) for path in (ROOT / "schemas").iterdir() if path.is_file() and path.suffix in {".json", ".jsonld"}]
    )
    value = {"schema_version": "hapa.language.documentation-manifest.v1", "reviewed_on": REVIEWED_ON, "entries": [entry(path) for path in paths]}
    target = ROOT / "docs" / "documentation-manifest.json"
    target.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
