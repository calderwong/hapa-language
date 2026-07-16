#!/usr/bin/env python3
"""Emit a deterministic, dependency-free Hapa Language verification inventory."""

import ast
import hashlib
import importlib.util
import json
import platform
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hapa_language.service import ROUTE_INVENTORY  # noqa: E402


CATEGORY_FILES = {
    "api_http": (
        "test_api_contract.py",
        "test_web_security.py",
        "test_onboarding_api.py",
        "test_lesson_api.py",
        "test_recommendation_surfaces.py",
        "test_sync_surfaces.py",
        "test_lineage_surfaces.py",
        "test_trajectory_surfaces.py",
    ),
    "cli": ("test_cli.py", "test_lesson_cli.py"),
    "sync_hypercore": (
        "test_sync.py",
        "test_sync_runtime.py",
        "test_sync_surfaces.py",
        "test_hypercore.py",
        "test_conflict_sync.py",
        "test_conflict_hypercore.py",
    ),
    "security_privacy_core": (
        "test_auth.py",
        "test_privacy.py",
        "test_artifacts.py",
        "test_corpus_store.py",
        "test_storage.py",
        "test_backup.py",
        "test_golden_fixtures.py",
        "test_web_security.py",
    ),
    "verification_gates": (
        "test_verification_schemas.py",
        "test_verification_storage.py",
        "test_verification_security.py",
        "test_verification_surfaces.py",
        "test_verification_smoke.py",
    ),
}

KEYWORDS = {
    "replay_idempotency": ("replay", "idempoten"),
    "auth": ("auth", "bearer", "bootstrap", "csrf", "session"),
    "privacy": ("privacy", "private", "consent", "canary"),
    "tamper_quarantine": ("tamper", "quarantine", "malformed", "forge"),
    "schema_contract": ("schema", "contract"),
    "migration_legacy": ("migration", "migrate", "legacy"),
    "property_determinism": ("permutation", "determin", "converge", "property"),
}


def _test_methods(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]


def _command_output(command):
    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        return completed.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _tool_version(command):
    output = _command_output(command)
    return output.splitlines()[0] if output else "unavailable"


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory():
    test_paths = sorted((ROOT / "tests").glob("test_*.py"))
    methods_by_file = {path.name: _test_methods(path) for path in test_paths}
    all_methods = [
        (name, method)
        for name, methods in methods_by_file.items()
        for method in methods
    ]
    schema_paths = sorted((ROOT / "schemas").glob("*.schema.json"))
    test_corpus = "\n".join(
        path.read_text(encoding="utf-8", errors="replace") for path in test_paths
    )
    schema_mentions = {
        path.name: path.name in test_corpus for path in schema_paths
    }
    categories = {}
    for category, filenames in CATEGORY_FILES.items():
        existing = [name for name in filenames if name in methods_by_file]
        categories[category] = {
            "files": len(existing),
            "test_methods": sum(len(methods_by_file[name]) for name in existing),
        }
    keyword_coverage = {}
    for category, keywords in KEYWORDS.items():
        matches = [
            (filename, method)
            for filename, method in all_methods
            if any(keyword in method.casefold() for keyword in keywords)
        ]
        keyword_coverage[category] = {
            "test_methods": len(matches),
            "files": len({filename for filename, _method in matches}),
        }

    hypercore_package = ROOT / "sidecar" / "node_modules" / "hypercore" / "package.json"
    hypercore_version = "unavailable"
    if hypercore_package.is_file():
        hypercore_version = json.loads(
            hypercore_package.read_text(encoding="utf-8")
        ).get("version", "unknown")
    tracked_evidence = [
        ROOT / "hapa_language" / "storage.py",
        ROOT / "hapa_language" / "corpus.py",
        ROOT / "hapa_language" / "smoke.py",
        ROOT / "tests" / "test_smoke.py",
        *(ROOT / "tests" / name for name in CATEGORY_FILES["verification_gates"]),
        ROOT / "scripts" / "verification_inventory.py",
    ]
    status = _command_output(("git", "status", "--porcelain"))
    dirty_count = 0 if status in {"", "unavailable"} else len(status.splitlines())
    dependencies = {
        "coverage": importlib.util.find_spec("coverage") is not None,
        "hypothesis": importlib.util.find_spec("hypothesis") is not None,
        "jsonschema": importlib.util.find_spec("jsonschema") is not None,
    }
    known_gaps = []
    if not dependencies["coverage"]:
        known_gaps.append("line_and_branch_coverage_engine_not_installed")
    if not dependencies["hypothesis"]:
        known_gaps.append("generative_property_framework_not_installed")
    if not dependencies["jsonschema"]:
        known_gaps.append("json_schema_metaschema_engine_not_installed")
    if not (ROOT / ".github" / "workflows").is_dir():
        known_gaps.append("multi_version_ci_matrix_not_committed")

    return {
        "ok": True,
        "schema_version": "hapa.language.verification-inventory.v1",
        "status": "inventory_with_known_gaps" if known_gaps else "complete",
        "repository": {
            "head": _tool_version(("git", "rev-parse", "--short", "HEAD")),
            "dirty_path_count": dirty_count,
        },
        "runtime": {
            "python": platform.python_version(),
            "node": _tool_version(("node", "--version")),
            "hypercore": hypercore_version,
        },
        "tests": {
            "files": len(test_paths),
            "test_methods": len(all_methods),
            "categories": categories,
            "named_coverage": keyword_coverage,
        },
        "schemas": {
            "files": len(schema_paths),
            "mentioned_by_filename": sum(schema_mentions.values()),
            "unmentioned_by_filename": sorted(
                name for name, mentioned in schema_mentions.items() if not mentioned
            ),
        },
        "surfaces": {
            "routes": len(ROUTE_INVENTORY),
            "get": sum(method == "GET" for method, *_rest in ROUTE_INVENTORY),
            "post": sum(method == "POST" for method, *_rest in ROUTE_INVENTORY),
            "mutations": sum(row[3] for row in ROUTE_INVENTORY),
        },
        "optional_verification_dependencies": dependencies,
        "known_gaps": known_gaps,
        "evidence_sha256": {
            path.relative_to(ROOT).as_posix(): _sha256(path)
            for path in tracked_evidence
            if path.is_file()
        },
        "commands": {
            "full_suite": "python3 -m unittest discover -s tests -t . -q",
            "smoke": "python3 -m hapa_language smoke",
            "verification_gates": (
                "python3 -m unittest -v "
                "tests.test_verification_schemas "
                "tests.test_verification_storage "
                "tests.test_verification_security "
                "tests.test_verification_surfaces "
                "tests.test_verification_smoke"
            ),
        },
    }


def main():
    print(
        json.dumps(
            inventory(),
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
