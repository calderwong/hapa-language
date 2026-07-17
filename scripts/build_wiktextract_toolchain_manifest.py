#!/usr/bin/env python3
"""Build or check the closed Wiktextract artifact inventory."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, List


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hapa_language.wiktextract_toolchain import scan_no_follow_artifact_tree


SCHEMA = "hapa.language.wiktextract-artifact-inventory.v1"
ROLE_BY_PREFIX = {
    "README.md": "custody_documentation",
    "runtime": "python_runtime",
    "sources": "source_archive",
    "wheelhouse": "wheel",
    "nltk-data": "runtime_data",
    "fixtures/provenance.json": "fixture_provenance",
    "fixtures/real": "licensed_real_fixture",
    "fixtures/derived": "derived_parser_fixture",
    "fixtures/adversarial": "adversarial_fixture",
    "harness": "execution_harness",
    "golden": "golden_output",
    "locks": "requirement_lock",
    "patches": "source_patch",
    "licenses": "license_notice",
    "receipts": "acceptance_receipt",
}


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def role_for(relative: str) -> str:
    for prefix, role in ROLE_BY_PREFIX.items():
        if relative == prefix or relative.startswith(prefix + "/"):
            return role
    raise ValueError("unclassified toolchain file: %s" % relative)


def build(root: Path, sealed_at: str) -> Dict[str, object]:
    entries: List[Dict[str, object]] = []
    scan = scan_no_follow_artifact_tree(root)
    for relative, facts in sorted(scan["files"].items()):
        if relative == "manifest.json":
            continue
        entries.append(
            {
                "path": relative,
                "role": role_for(relative),
                "bytes": facts["bytes"],
                "sha256": facts["sha256"],
            }
        )
    return {
        "schema_version": SCHEMA,
        "sealed_at": sealed_at,
        "entries": entries,
        "inventory_sha256": sha256(canonical_json(entries).encode("utf-8")),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--sealed-at", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = (json.dumps(build(args.root, args.sealed_at), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    target = args.root / "manifest.json"
    if args.check:
        if not target.is_file() or target.read_bytes() != expected:
            raise SystemExit("Wiktextract toolchain manifest is stale")
        return 0
    target.write_bytes(expected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
