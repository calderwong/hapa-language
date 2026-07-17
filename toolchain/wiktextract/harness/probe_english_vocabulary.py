#!/usr/bin/env python3
"""Verify the governed English vocabulary set and fixed classification probes."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from wiktextract.extractor.en.english_words import english_words
from wiktextract.extractor.en.form_descriptions import classify_desc


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("probe_path", type=Path)
    args = parser.parse_args()
    value = json.loads(args.probe_path.read_text(encoding="utf-8"))
    candidate = value["candidate"]
    sorted_words = sorted(english_words)
    vocabulary_bytes = ("\n".join(sorted_words) + "\n").encode("utf-8")
    observed = {
        row["text"]: classify_desc(row["text"])
        for row in value["cases"]
    }
    expected = {row["text"]: row["candidate"] for row in value["cases"]}
    if (
        len(english_words) != candidate["english_words_count"]
        or hashlib.sha256(vocabulary_bytes).hexdigest()
        != candidate["english_words_sha256"]
        or observed != expected
    ):
        raise SystemExit("English vocabulary differential differs")
    print(
        canonical_json(
            {
                "schema_version": "hapa.language.english-vocabulary-probe.v1",
                "outcome": "verified",
                "runtime_data": candidate["runtime_data"],
                "english_words_count": len(english_words),
                "english_words_bytes": len(vocabulary_bytes),
                "english_words_sha256": hashlib.sha256(vocabulary_bytes).hexdigest(),
                "classifications": observed,
                "probe_sha256": hashlib.sha256(
                    args.probe_path.read_bytes()
                ).hexdigest(),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
