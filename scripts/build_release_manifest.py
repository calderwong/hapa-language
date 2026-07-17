#!/usr/bin/env python3
"""Refresh the local byte bindings in the dated release manifest.

This builder deliberately preserves every historical claim and external
artifact row.  It only rebinds the two application-owned files whose current
digests are enforced by ``tests.test_hapa_manifest`` and then refreshes the
manifest sidecar.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, Mapping


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "release" / "manifest.json"
SIDECAR_PATH = ROOT / "release" / "manifest.sha256"
SCHEMA = "hapa.language.release-manifest.v1"
LOCAL_BINDINGS = (
    "docs/documentation-manifest.json",
    "hapa-node.json",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _render(value: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")


def build() -> Dict[str, Any]:
    value = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA:
        raise SystemExit("release manifest schema is unsupported")
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, list):
        raise SystemExit("release manifest artifacts are invalid")
    for relative in LOCAL_BINDINGS:
        matches = [
            row
            for row in artifacts
            if isinstance(row, dict)
            and row.get("repository") == "application"
            and row.get("path") == relative
        ]
        if len(matches) != 1:
            raise SystemExit(
                "release manifest must contain one application row for %s"
                % relative
            )
        matches[0]["sha256"] = _sha256(ROOT / relative)
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail without writing when either generated file is stale",
    )
    arguments = parser.parse_args()
    manifest_bytes = _render(build())
    sidecar_bytes = (
        hashlib.sha256(manifest_bytes).hexdigest() + "  manifest.json\n"
    ).encode("ascii")
    if arguments.check:
        if (
            MANIFEST_PATH.read_bytes() != manifest_bytes
            or SIDECAR_PATH.read_bytes() != sidecar_bytes
        ):
            print("release manifest is stale", file=sys.stderr)
            return 1
        return 0
    MANIFEST_PATH.write_bytes(manifest_bytes)
    SIDECAR_PATH.write_bytes(sidecar_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
