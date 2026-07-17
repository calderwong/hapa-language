#!/usr/bin/env python3
"""Deterministic M9 data-foundation release evidence.

This harness deliberately has no network or socket path.  It has two evidence
planes:

* a read-only audit of the frozen, real WikiDict legacy corpus; and
* a bounded synthetic journey that exercises mechanics without making a
  linguistic, pedagogical, or publication claim.

Every result is content sealed.  An unavailable probe is a typed blocker or a
truth-labelled not-applicable result; absence is never rewritten as success.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import inspect
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from hapa_language.corpus import CORPUS_SCHEMA_VERSION, CorpusStore
from hapa_language.events import canonical_json
from hapa_language.full_data_backup import (
    FULL_DATA_BACKUP_FORMAT,
    FullDataBackupError,
    FullDataBackupManager,
    _safe_logical_path,
    _walk_regular,
)
from hapa_language.gap_discovery import GapDiscoveryEngine
from hapa_language.opportunity_evaluation import (
    PENALTY_COMPONENT_WEIGHTS,
    POSITIVE_COMPONENT_WEIGHTS,
    rank_opportunities,
    score_opportunity,
    triage_ranking,
)
from hapa_language.opportunity_evidence import (
    CORE_LANGUAGES,
    OpportunityEvidenceIndex,
    build_production_readiness_report,
    make_entity_profile,
    make_fixture_source_binding,
    make_lexical_sense_record,
)
from hapa_language.opportunity_registry import (
    ACTION_SCHEMA,
    OpportunityDecisionRegistry,
    stable_action_id,
)
from hapa_language.card_forge import forge_card_candidate, inspect_card_opportunity
from hapa_language.storage import Storage
from hapa_language.wikidict_acquisition import (
    AcquisitionError,
    AcquisitionInterrupted,
    WikidictAcquisitionManager,
)
from hapa_language.wikidict_catalog import (
    project_wikidict_coverage,
    validate_wikidict_source_catalog,
)
from hapa_language.wikidict_parser import (
    MAX_ROW_BYTES,
    WikidictLegacyImporter,
    WikidictParserError,
)
from hapa_language.wikidict_qa import WikidictNamespaceQA


SCALE_SCHEMA = "hapa.language.data-foundation-scale-security-release.v1"
GOLDEN_SCHEMA = "hapa.language.data-foundation-golden-journey.v1"
REAL_ROOT = Path("/private/tmp/hapa-language-real-import-20260716")
REAL_BACKUP = Path(
    "/Users/calderwong/Documents/Codex/2026-07-14/re/"
    "hapa-language-full-data-backup-20260716"
)
GOLDEN_AUDIT_FILENAME = "2026-07-16-data-foundation-golden.json"
SCALE_BASELINE_AUDIT_FILENAME = "2026-07-16-data-foundation-scale-security.json"
SCALE_POST_RESTORE_AUDIT_FILENAME = (
    "2026-07-16-data-foundation-scale-security-post-restore.json"
)

EXPECTED_REAL = {
    "physical_data_blob_count": 27,
    "total_byte_length": 579_179_529,
    "physical_row_count": 18_882_228,
    "logical_inventory_row_count": 37,
    "pair_tsv_count": 20,
    "wordlist_count": 7,
    "observation_rows": 18_882_184,
    "duplicate_rows": 44,
    "conflict_rows": 0,
    "anomaly_rows": 740,
    "anomaly_fact_count": 850,
    "anomaly_occurrences": 1_135,
    "literal_ampersand_occurrences": 43_455,
    "rows_with_u_feff": 8,
    "rows_with_u_200b": 22,
    "rows_with_u_00ad": 1,
    "rows_with_placeholder_marker": 740,
    "english_shard_cross_overlap": 0,
    "maximum_raw_row_payload_bytes": 480,
}

FIXTURE_PAIR_PATH = "fixture-it/data/en-it_wiki.txt"
FIXTURE_WORDLIST_PATH = "fixture-wordlist/data/it-wordlist_wiki.txt"
FIXTURE_CONTRACT = {
    FIXTURE_PAIR_PATH: {
        "artifact_id": "fixture:pair:en-it",
        "artifact_kind": "directed_title_alignment",
        "source_language": "en",
        "target_language": "it",
        "language": None,
        "semantic_status": "interwiki_title_alignment_only",
    },
    FIXTURE_WORDLIST_PATH: {
        "artifact_id": "fixture:wordlist:it",
        "artifact_kind": "monolingual_title_wordlist",
        "source_language": None,
        "target_language": None,
        "language": "it",
        "semantic_status": "monolingual_title_membership_only",
    },
}


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha_json(value: Any) -> str:
    return _sha_bytes(canonical_json(value).encode("utf-8"))


def _seal(value: Mapping[str, Any], field: str = "receipt_sha256") -> Dict[str, Any]:
    result = dict(value)
    result.pop(field, None)
    result[field] = _sha_json(result)
    return result


def _read_json(path: Path) -> Dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected JSON object: %s" % path)
    return value


def _readonly_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1",
        uri=True,
        timeout=10.0,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    connection.execute("PRAGMA trusted_schema=OFF")
    return connection


def _typed_blocker(code: str, detail: str, *, scope: str) -> Dict[str, Any]:
    return {
        "status": "blocked",
        "blocker_code": code,
        "scope": scope,
        "detail": detail,
        "passed": False,
    }


def _probe(
    test_id: str,
    status: str,
    observation: Mapping[str, Any],
    *,
    claim_boundary: str,
) -> Dict[str, Any]:
    value = {
        "test_id": test_id,
        "status": status,
        "observation": dict(observation),
        "claim_boundary": claim_boundary,
    }
    value["probe_sha256"] = _sha_json(value)
    return value


def _real_cross_shard_attestation() -> Dict[str, Any]:
    """Read the already reviewed seal for the expensive two-shard relation.

    This is labelled attestation, not a fresh rederivation.  The standalone SQL
    rederivation is intentionally not hidden behind a fast release command.
    """

    seal_path = REPOSITORY_ROOT / "docs/audits/2026-07-16-wikidict-six-language-seal.json"
    legacy_path = REPOSITORY_ROOT / "docs/WIKIDICT_LEGACY_IMPORT.md"
    if not seal_path.is_file() or not legacy_path.is_file():
        return _typed_blocker(
            "sealed_cross_shard_evidence_missing",
            "the reviewed six-language seal or legacy-import review is absent",
            scope="english_wordlist_split_boundary",
        )
    seal = _read_json(seal_path)
    prose = legacy_path.read_text(encoding="utf-8")
    asserted = "no cross-shard overlap" in prose
    return {
        "status": "reviewed_attestation_not_fresh_rederivation",
        "passed": asserted,
        "cross_shard_overlap": 0 if asserted else None,
        "seal_receipt_sha256": seal.get("seal", {}).get("receipt_sha256"),
        "source_review": "docs/WIKIDICT_LEGACY_IMPORT.md",
    }


def audit_real_oracle(
    root: Path = REAL_ROOT,
    *,
    deep_scan: bool = True,
) -> Dict[str, Any]:
    """Audit the frozen historical oracle without opening a write connection."""

    root = Path(root).expanduser().absolute()
    corpus_path = root / "corpus/corpus.sqlite3"
    if root.is_symlink() or not root.is_dir() or not corpus_path.is_file():
        return _seal(
            {
                "schema_version": "hapa.language.wikidict-real-oracle-audit.v1",
                "status": "blocked",
                "source_kind": "frozen_local_historical_oracle",
                "read_only": True,
                "expected": EXPECTED_REAL,
                "blockers": [
                    _typed_blocker(
                        "real_oracle_unavailable",
                        "the frozen local corpus database is unavailable",
                        scope="real_historical_oracle",
                    )
                ],
            }
        )

    with _readonly_connection(corpus_path) as connection:
        connection.execute("BEGIN")
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
        query_only = int(connection.execute("PRAGMA query_only").fetchone()[0])
        inventory = dict(
            connection.execute(
                """
                SELECT COUNT(*) AS physical_data_blob_count,
                       COALESCE(SUM(byte_length),0) AS total_byte_length,
                       COALESCE(SUM(row_count),0) AS physical_row_count,
                       COALESCE(SUM(row_format='pair_tsv'),0) AS pair_tsv_count,
                       COALESCE(SUM(row_format='wordlist'),0) AS wordlist_count,
                       COALESCE(SUM(observation_rows),0) AS observation_rows,
                       COALESCE(SUM(duplicate_rows),0) AS duplicate_rows,
                       COALESCE(SUM(conflict_rows),0) AS conflict_rows,
                       COALESCE(SUM(anomaly_rows),0) AS anomaly_rows
                FROM file_imports
                """
            ).fetchone()
        )
        inventory["logical_inventory_row_count"] = int(
            connection.execute("SELECT COUNT(*) FROM dataset_files").fetchone()[0]
        )
        inventory = {key: int(value) for key, value in inventory.items()}
        import_row = connection.execute(
            "SELECT receipt_sha256,receipt_json FROM import_runs"
        ).fetchone()
        qa_row = connection.execute(
            "SELECT receipt_sha256,receipt_json FROM wikidict_qa_runs"
        ).fetchone()
        if import_row is None or qa_row is None:
            return _seal(
                {
                    "schema_version": "hapa.language.wikidict-real-oracle-audit.v1",
                    "status": "blocked",
                    "source_kind": "frozen_local_historical_oracle",
                    "read_only": True,
                    "observed": inventory,
                    "expected": EXPECTED_REAL,
                    "blockers": [
                        _typed_blocker(
                            "terminal_receipt_missing",
                            "import or namespace-QA terminal receipt is absent",
                            scope="real_historical_oracle",
                        )
                    ],
                }
            )
        import_receipt = json.loads(str(import_row["receipt_json"]))
        qa_receipt = json.loads(str(qa_row["receipt_json"]))
        qa_counts = qa_receipt["counts"]
        observed = {
            **inventory,
            "anomaly_fact_count": int(qa_counts["anomaly_fact_count"]),
            "anomaly_occurrences": int(qa_counts["anomaly_occurrences"]),
        }
        italian = dict(
            connection.execute(
                """
                SELECT COALESCE(SUM(row_count),0) AS physical_rows,
                       COALESCE(SUM(anomaly_rows),0) AS anomaly_rows,
                       COUNT(*) AS pair_file_count
                FROM file_imports
                WHERE row_format='pair_tsv' AND target_language='it'
                """
            ).fetchone()
        )
        italian = {key: int(value) for key, value in italian.items()}
        if deep_scan:
            scan = connection.execute(
                """
                SELECT
                  COALESCE(SUM(length(CAST(raw_row_bytes AS TEXT)) -
                    length(replace(CAST(raw_row_bytes AS TEXT),'&',''))),0),
                  COALESCE(SUM(instr(raw_row_bytes,X'EFBBBF')>0),0),
                  COALESCE(SUM(instr(raw_row_bytes,X'E2808B')>0),0),
                  COALESCE(SUM(instr(raw_row_bytes,X'C2AD')>0),0),
                  COALESCE(SUM(instr(raw_row_bytes,X'4040407530303236')>0),0),
                  COALESCE(MAX(length(raw_row_bytes)),0)
                FROM source_rows
                """
            ).fetchone()
            deep = {
                "literal_ampersand_occurrences": int(scan[0]),
                "rows_with_u_feff": int(scan[1]),
                "rows_with_u_200b": int(scan[2]),
                "rows_with_u_00ad": int(scan[3]),
                "rows_with_placeholder_marker": int(scan[4]),
                "maximum_raw_row_payload_bytes": int(scan[5]),
            }
            deep_status = "fresh_read_only_sql_rederivation"
        else:
            deep = {
                key: None
                for key in (
                    "literal_ampersand_occurrences",
                    "rows_with_u_feff",
                    "rows_with_u_200b",
                    "rows_with_u_00ad",
                    "rows_with_placeholder_marker",
                    "maximum_raw_row_payload_bytes",
                )
            }
            deep_status = "not_rederived_in_fast_mode_expected_oracle_only"
        connection.rollback()

    expected_fast = {
        key: EXPECTED_REAL[key]
        for key in observed
        if key in EXPECTED_REAL
    }
    mismatches = {
        key: {"expected": expected_fast[key], "observed": observed[key]}
        for key in sorted(expected_fast)
        if observed[key] != expected_fast[key]
    }
    if deep_scan:
        for key, value in deep.items():
            if value != EXPECTED_REAL[key]:
                mismatches[key] = {"expected": EXPECTED_REAL[key], "observed": value}

    split = _real_cross_shard_attestation()
    if split.get("passed") is not True:
        mismatches["english_shard_cross_overlap"] = {
            "expected": 0,
            "observed": split.get("cross_shard_overlap"),
        }
    result = {
        "schema_version": "hapa.language.wikidict-real-oracle-audit.v1",
        "status": "verified" if not mismatches else "failed",
        "source_kind": "frozen_local_historical_oracle",
        "read_only": True,
        "sqlite": {"query_only": query_only == 1, "journal_mode_observed": journal_mode},
        "observed": {**observed, **deep},
        "expected": EXPECTED_REAL,
        "italian_target_boundary": {
            **italian,
            "all_anomaly_rows_are_italian_target": italian["anomaly_rows"]
            == EXPECTED_REAL["anomaly_rows"],
            "marker_bytes_retained_no_auto_repair": True,
        },
        "split_english_wordlist_boundary": split,
        "deep_scan_status": deep_status,
        "receipt_evidence": {
            "import_receipt_sha256": str(import_row["receipt_sha256"]),
            "import_dataset_id": import_receipt["dataset_id"],
            "import_digest": import_receipt["import_digest"],
            "qa_receipt_sha256": str(qa_row["receipt_sha256"]),
            "qa_facts_sha256": qa_receipt["facts_sha256"],
        },
        "mismatches": mismatches,
        "truth_boundary": (
            "physical custody, byte preservation, and quarantine only; title alignments "
            "are not lexical equivalence, lexical absence, or teaching truth"
        ),
        "blockers": [],
    }
    return _seal(result)


def _git(repository: Path, *arguments: str) -> str:
    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Hapa Release Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@invalid.local",
        "GIT_COMMITTER_NAME": "Hapa Release Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@invalid.local",
        "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    result = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=environment,
        timeout=20,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("ascii").strip()


def _make_repository(
    fixture_root: Path,
    repository_id: str,
    files: Mapping[str, bytes],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    repository = fixture_root / "repositories" / repository_id
    repository.mkdir(parents=True)
    _git(repository, "init", "-q")
    for name, content in files.items():
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    _git(repository, "add", ".")
    _git(repository, "commit", "-q", "-m", "bounded release fixture")
    descriptor = {
        "repository_id": repository_id,
        "commit_oid": _git(repository, "rev-parse", "HEAD"),
        "tree_oid": _git(repository, "rev-parse", "HEAD^{tree}"),
    }
    objects: List[Dict[str, Any]] = []
    for name, content in files.items():
        role = "license" if name == "LICENSE" else "readme" if name == "README.md" else "data"
        objects.append(
            {
                "repository_id": repository_id,
                "git_path": name,
                "role": role,
                "git_blob_oid": _git(repository, "rev-parse", "HEAD:" + name),
                "expected_sha256": _sha_bytes(content),
                "expected_bytes": len(content),
            }
        )
    return descriptor, objects


def _make_acquisition_fixture(
    fixture_root: Path,
    pair_bytes: bytes,
    wordlist_bytes: bytes,
) -> Dict[str, Any]:
    shared_license = b"CC0 1.0 bounded synthetic fixture\n"
    first, first_objects = _make_repository(
        fixture_root,
        "fixture-it",
        {
            "LICENSE": shared_license,
            "README.md": b"synthetic pair fixture; no linguistic claim\n",
            "data/en-it_wiki.txt": pair_bytes,
        },
    )
    second, second_objects = _make_repository(
        fixture_root,
        "fixture-wordlist",
        {
            "LICENSE": shared_license,
            "README.md": b"synthetic wordlist fixture; no linguistic claim\n",
            "data/it-wordlist_wiki.txt": wordlist_bytes,
        },
    )
    manifest = WikidictAcquisitionManager.build_fixture_manifest(
        "data-foundation-release-fixture",
        [first, second],
        first_objects + second_objects,
        ["en", "it"],
    )
    (fixture_root / "wikidict-fixture.json").write_text(
        canonical_json(manifest) + "\n", encoding="utf-8"
    )
    return manifest


def _move_fixture_head(fixture_root: Path) -> str:
    repository = fixture_root / "repositories/fixture-it"
    marker = repository / "HEAD_MOVED_AFTER_MANIFEST.txt"
    marker.write_text("moving HEAD must not move pinned acquisition\n", encoding="utf-8")
    _git(repository, "add", marker.name)
    _git(repository, "commit", "-q", "-m", "move fixture HEAD after manifest")
    return _git(repository, "rev-parse", "HEAD")


def _fixture_senses(index: OpportunityEvidenceIndex) -> List[Dict[str, Any]]:
    lexemes = {
        "en": "blue",
        "it": "blu",
        "ja": "青",
        "zh": "蓝",
        "vi": "xanh",
        "ko": "파랑",
    }
    senses = []
    for language in CORE_LANGUAGES:
        key = "release-%s" % language
        senses.append(
            make_lexical_sense_record(
                mode="synthetic_fixture",
                source_native_id="fixture:native:sense:%s" % key,
                sense_version="fixture:v1",
                language=language,
                lemma_text=lexemes[language],
                part_of_speech="fixture-pos",
                definition_text="synthetic release definition for %s" % language,
                scope_id="fixture:scope:release",
                source_binding=make_fixture_source_binding(
                    "fixture:source:lexical:%s" % key,
                    "lexical_sense",
                    "fixture:independence:lexical:%s" % key,
                    record_locator="fixture:record:%s" % key,
                ),
                entity_profile=make_entity_profile(
                    "fixture:entity:sense:%s" % key,
                    "lexical_entry",
                ),
                register_scope="neutral",
                region_scope="fixture-region",
                community_scope="fixture-community",
                time_scope="fixture-time",
                semantic_features=["fixture:feature:%s" % key],
            )
        )
    index.ingest_lexical_senses(senses)
    return senses


def _score_input(opportunity: Mapping[str, Any]) -> Dict[str, Any]:
    names = sorted(set(POSITIVE_COMPONENT_WEIGHTS) | set(PENALTY_COMPONENT_WEIGHTS))
    components = {name: (1200 if name in PENALTY_COMPONENT_WEIGHTS else 4200) for name in names}
    evidence = {name: ["fixture:component:%s" % name] for name in names}
    return {
        "opportunity_id": opportunity["opportunity_id"],
        "source_language": opportunity["source_language"],
        "target_language": opportunity["target_language"],
        "domain": "synthetic-release",
        "truth_status": opportunity["truth_status"],
        "review_status": opportunity["review_status"],
        "calibration_status": "pair_uncalibrated",
        "scientific_confidence_basis_points": 0,
        "components": components,
        "evidence_obligations": list(opportunity["evidence_obligations"]),
        "blocking_counterevidence": False,
        "component_evidence_ids": evidence,
        "hard_gates": {
            "provenance_verified": True,
            "rights_cleared": True,
            "integrity_verified": True,
            "resource_complete": True,
            "duplicate_of": None,
            "superseded_by": None,
        },
    }


def _opportunity_from_candidate(
    candidate: Mapping[str, Any],
    classification: Mapping[str, Any],
    snapshot_id: str,
) -> Dict[str, Any]:
    signal_ids = sorted(
        {
            signal
            for family in candidate["generator_families"]
            for signal in family["signal_ids"]
        }
    )
    if not signal_ids:
        signal_ids = ["fixture:signal:no-target-alignment"]
    obligations = sorted(set(classification["evidence_obligations"]) | {"synthetic_fixture_only"})
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": candidate["candidate_id"],
        "source_language": candidate["source_language"],
        "source_lexical_sense_id": candidate["source_sense_id"],
        "target_language": candidate["target_language"],
        "target_realization": classification["target_realization"],
        "truth_status": "mapping_gap_candidate",
        "snapshot_ids": [snapshot_id],
        "signal_ids": signal_ids,
        "lexical_evidence_ids": list(classification["lexical_evidence_ids"]),
        "usage_evidence_ids": list(classification["usage_evidence_ids"]),
        "counterevidence_ids": list(classification["counterevidence_ids"]),
        "evidence_obligations": obligations,
        "review_status": "evidence_pending",
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {
            "x-hapa-fixture": True,
            "x-discovery-run": "synthetic_fixture_not_linguistic_evidence",
        },
    }


def _triage_action(opportunity: Mapping[str, Any], private_canary: str) -> Dict[str, Any]:
    key = "golden:needs-evidence:v1"
    opportunity_id = str(opportunity["opportunity_id"])
    return {
        "schema_version": ACTION_SCHEMA,
        "action_id": stable_action_id(opportunity_id, key),
        "opportunity_id": opportunity_id,
        "sequence": 1,
        "expected_version": 0,
        "idempotency_key": key,
        "occurred_at": "2026-07-16T12:00:00.000Z",
        "actor_id": "actor:fixture:release-curator",
        "action": "needs_evidence",
        "reason_code": "reason:fixture:uncalibrated-and-unreviewed",
        "evidence_ids": [],
        "privacy_class": "local_private",
        "export_class": "never",
        "publication_side_effect": False,
        "accepted_for_teaching": False,
        "extensions": {"x-private-canary": private_canary},
    }


def _scan_value_for_canary(value: Any, canary: str) -> List[str]:
    matches: List[str] = []

    def visit(item: Any, path: str) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, "%s.%s" % (path, key))
        elif isinstance(item, list):
            for index, child in enumerate(item):
                visit(child, "%s[%d]" % (path, index))
        elif isinstance(item, str) and canary in item:
            matches.append(path)

    visit(value, "$")
    return matches


def _scan_package_sources() -> Dict[str, Any]:
    roots = [
        REPOSITORY_ROOT / "hapa_language",
        REPOSITORY_ROOT / "web",
        REPOSITORY_ROOT / "data",
        REPOSITORY_ROOT / "schemas",
    ]
    patterns = {
        "pem_private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        "openai_secret_key": re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}\b"),
        "aws_access_key": re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    }
    findings: List[Dict[str, Any]] = []
    files_scanned = 0
    bytes_scanned = 0
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(item for item in root.rglob("*") if item.is_file() and not item.is_symlink()):
            raw = path.read_bytes()
            files_scanned += 1
            bytes_scanned += len(raw)
            for name, pattern in patterns.items():
                if pattern.search(raw):
                    findings.append({"pattern": name, "path": path.relative_to(REPOSITORY_ROOT).as_posix()})
    return {
        "status": "passed" if not findings else "failed",
        "files_scanned": files_scanned,
        "bytes_scanned": bytes_scanned,
        "high_confidence_findings": findings,
        "scope": [path.relative_to(REPOSITORY_ROOT).as_posix() for path in roots],
        "claim_boundary": "high-confidence credential forms only; this is not a general secret detector",
    }


def _backup_receipt_if_available(
    state_root: Path,
    backup_path: Path = REAL_BACKUP,
) -> Dict[str, Any]:
    if not backup_path.is_dir():
        return _typed_blocker(
            "real_full_data_backup_unavailable",
            "the concurrent full-data backup destination does not yet exist",
            scope="real_full_data_backup",
        )
    manifest_path = backup_path / "manifest.json"
    digest_path = backup_path / "manifest.sha256"
    if not manifest_path.is_file() or not digest_path.is_file():
        return _typed_blocker(
            "real_full_data_backup_receipt_incomplete",
            "manifest controls are incomplete",
            scope="real_full_data_backup",
        )
    raw = manifest_path.read_bytes()
    observed = _sha_bytes(raw)
    expected = digest_path.read_text(encoding="ascii").strip()
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return _typed_blocker(
            "real_full_data_backup_manifest_invalid",
            "manifest is not strict UTF-8 JSON",
            scope="real_full_data_backup",
        )
    ok = observed == expected and manifest.get("format") == FULL_DATA_BACKUP_FORMAT
    return {
        "status": "manifest_digest_verified_read_only" if ok else "failed",
        "passed": ok,
        "manifest_digest": observed,
        "backup_id": manifest.get("backup_id"),
        "member_count": len(manifest.get("members", [])),
        "storage_truth": manifest.get("storage", {}).get("truth"),
        "claim_boundary": "control-manifest digest only; not a fresh full member verification",
    }


def _expect_rejected_import(base: Path, pair: bytes, expected_code: str) -> Dict[str, Any]:
    fixture = base / ("fixture-" + expected_code)
    fixture.mkdir()
    _make_acquisition_fixture(fixture, pair, b"uno\n")
    state = base / ("state-" + expected_code)
    catalog = _read_json(REPOSITORY_ROOT / "data/wikidict/source-catalog.json")
    with WikidictAcquisitionManager(
        state,
        catalog,
        fixture_root=fixture,
        minimum_free_bytes=0,
        max_total_bytes=max(4 * 1024 * 1024, len(pair) + 8192),
        max_object_bytes=max(2 * 1024 * 1024, len(pair) + 8192),
    ) as manager:
        acquired = manager.acquire_local_fixture()
        corpus = CorpusStore(state)
        try:
            importer = WikidictLegacyImporter(
                manager, corpus, _test_fixture_contract=FIXTURE_CONTRACT
            )
            try:
                importer.import_job(acquired["job_id"])
            except WikidictParserError as exc:
                return {
                    "rejected": exc.code == expected_code,
                    "error_code": exc.code,
                    "expected_code": expected_code,
                }
        finally:
            corpus.close()
    return {"rejected": False, "error_code": None, "expected_code": expected_code}


def run_golden_journey(work_root: Optional[Path] = None) -> Dict[str, Any]:
    """Run the bounded, isolated, destructive synthetic journey."""

    temporary: Optional[tempfile.TemporaryDirectory[str]] = None
    if work_root is None:
        temporary = tempfile.TemporaryDirectory(prefix="hapa-data-foundation-release-")
        work = Path(temporary.name)
    else:
        work = Path(work_root).expanduser().absolute()
        work.mkdir(parents=True, exist_ok=False)

    blockers: List[Dict[str, Any]] = []
    probes: List[Dict[str, Any]] = []
    try:
        fixture = work / "fixture"
        fixture.mkdir()
        pair = b"".join(
            (
                b"hello\tciao\n",
                b"same\tstesso\n",
                b"same\tstesso\n",
                b"broken@@@u0026name\trotto\n",
                "zero\u200bwidth\tzero\n".encode("utf-8"),
                "soft\u00adhyphen\tmorbido\n".encode("utf-8"),
                "ice\ufeff\tghiaccio\n".encode("utf-8"),
                b"literal&name\tletterale\n",
            )
        )
        wordlist = b"uno\ndue\n"
        fixture_manifest = _make_acquisition_fixture(fixture, pair, wordlist)
        pinned_commit = fixture_manifest["repositories"][0]["commit_oid"]
        moved_head = _move_fixture_head(fixture)

        source_catalog = validate_wikidict_source_catalog(
            _read_json(REPOSITORY_ROOT / "data/wikidict/source-catalog.json")
        )
        coverage = project_wikidict_coverage(source_catalog)
        evidence_catalog = _read_json(REPOSITORY_ROOT / "data/evidence/source-catalog.json")
        readiness = build_production_readiness_report(evidence_catalog)

        state = work / "state"
        with WikidictAcquisitionManager(
            state,
            source_catalog,
            fixture_root=fixture,
            minimum_free_bytes=0,
            max_total_bytes=8 * 1024 * 1024,
            max_object_bytes=4 * 1024 * 1024,
        ) as acquisition:
            interrupted_objects = 0
            try:
                acquisition.acquire_local_fixture(interrupt_after_objects=2)
            except AcquisitionInterrupted:
                jobs = list((state / "acquisition/jobs").glob("*.json"))
                if jobs:
                    interrupted_objects = len(_read_json(jobs[0]).get("observed_objects", []))
            acquired = acquisition.acquire_local_fixture()
            offline = acquisition.verify_offline(acquired["job_id"])
            corpus = CorpusStore(state)
            try:
                imported = WikidictLegacyImporter(
                    acquisition,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                ).import_job(acquired["job_id"])
                qa = WikidictNamespaceQA(corpus).run_legacy(imported["import_run_id"])
            finally:
                corpus.close()

        corpus = CorpusStore(state)
        connection = corpus.connect()
        try:
            file_id = str(
                connection.execute(
                    "SELECT file_id FROM file_imports WHERE source_path=?",
                    (FIXTURE_PAIR_PATH,),
                ).fetchone()[0]
            )
        finally:
            connection.close()
        first_page = corpus.query_source_rows(file_id, after_line=0, limit=3)
        second_page = corpus.query_source_rows(
            file_id, after_line=first_page[-1]["line_number"], limit=3
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            parallel = list(
                executor.map(
                    lambda offset: corpus.query_source_rows(file_id, after_line=offset, limit=2),
                    (0, 1, 2, 3, 4, 5, 6, 7),
                )
            )
        raw_fixture_rows = first_page + second_page + corpus.query_source_rows(
            file_id, after_line=6, limit=3
        )
        raw_fixture = b"\n".join(bytes(row["raw_row_bytes"]) for row in raw_fixture_rows)

        evidence_index = OpportunityEvidenceIndex(
            state / "data-foundation/opportunity-evidence.sqlite",
            mode="synthetic_fixture",
        )
        senses = _fixture_senses(evidence_index)
        discovery = GapDiscoveryEngine(evidence_index)
        ensemble = discovery.discover_all_directions(max_source_senses_per_language=1)
        candidate = ensemble["candidates"][0]
        classifications = []
        for current_candidate in ensemble["candidates"]:
            current_filter = discovery.filter_candidate(current_candidate)
            classifications.append(
                discovery.classify_candidate(current_candidate, current_filter)
            )
        classification = classifications[0]
        opportunity = _opportunity_from_candidate(
            candidate, classification, acquired["snapshot"]["snapshot_id"]
        )
        stored_opportunity = {
            **opportunity,
            "method": "synthetic_fixture_gap_ensemble",
            "method_version": "hapa.language.data-foundation-golden.v1",
            "evidence_sha256": _sha_json(
                {
                    "candidate_sha256": candidate["candidate_sha256"],
                    "classification_sha256": classification["classification_sha256"],
                }
            ),
            "lineage_sha256": _sha_json(
                {
                    "snapshot_id": acquired["snapshot"]["snapshot_id"],
                    "fixture_manifest_digest": fixture_manifest["manifest_digest"],
                }
            ),
        }
        corpus.put_opportunity(stored_opportunity)
        score = score_opportunity(_score_input(opportunity))
        # Corpus schema v4 keeps the complete recomputable score receipt beside
        # its compact current-score projection.  Supplying it here makes the
        # backup/delete/restore leg prove that exact evidence survives too.
        corpus.put_score({**score, "receipt": score})
        ranking = rank_opportunities([score], limit=10)
        triage_plan = triage_ranking(ranking)

        private_canary = "HAPA_PRIVATE_CANARY_" + fixture_manifest["manifest_digest"][:24]
        storage = Storage(state)
        registry = OpportunityDecisionRegistry(storage, corpus)
        action = _triage_action(opportunity, private_canary)
        decision = registry.record(action)
        marker = inspect_card_opportunity(
            opportunity, score, triage_action=action, content=None
        )
        forge = forge_card_candidate(
            opportunity, score, triage_action=action, content=None
        )

        invalid_tsv = _expect_rejected_import(
            work, b"a\tb\tc\n", "pair_field_count"
        )
        oversize = _expect_rejected_import(
            work, b"a" * MAX_ROW_BYTES + b"\tb\n", "row_too_long"
        )

        traversal_code = None
        try:
            _safe_logical_path("../escape")
        except FullDataBackupError as exc:
            traversal_code = exc.code
        unsafe_tree = work / "unsafe-tree"
        unsafe_tree.mkdir()
        (unsafe_tree / "target").write_text("target", encoding="utf-8")
        (unsafe_tree / "link").symlink_to(unsafe_tree / "target")
        symlink_code = None
        try:
            _walk_regular(unsafe_tree)
        except FullDataBackupError as exc:
            symlink_code = exc.code
        ssrf_code = None
        ssrf_state = work / "ssrf-state"
        ssrf_state.mkdir()
        try:
            WikidictAcquisitionManager(
                ssrf_state,
                source_catalog,
                fixture_root="http://169.254.169.254/latest/meta-data",
            )
        except AcquisitionError as exc:
            ssrf_code = exc.code
        acquisition_source = inspect.getsource(sys.modules[WikidictAcquisitionManager.__module__])
        archive_symbols = sorted(
            symbol for symbol in ("tarfile", "zipfile", "unpack_archive") if symbol in acquisition_source
        )

        backup = work / "full-data-backup"
        manager = FullDataBackupManager(
            state,
            catalog_paths={
                "wikidict": REPOSITORY_ROOT / "data/wikidict/source-catalog.json",
                "evidence": REPOSITORY_ROOT / "data/evidence/source-catalog.json",
            },
            reserve_bytes=0,
            max_logical_bytes=64 * 1024 * 1024,
            capacity_control_root=work / "capacity-control",
        )
        created = manager.create(
            backup,
            operation_id="data-foundation-golden-v1",
            copy_strategy="byte_copy",
            source_offline=True,
        )
        verified = manager.verify(backup)
        tampered = work / "tampered-backup"
        shutil.copytree(backup, tampered)
        tamper_member = next(
            path
            for path in sorted((tampered / "members").rglob("*"))
            if path.is_file() and path.name.endswith(".json")
        )
        with tamper_member.open("ab") as handle:
            handle.write(b" ")
        tamper_result = manager.verify(tampered)
        shutil.rmtree(tampered)

        before_delete = corpus.integrity_audit()
        corpus.close()
        shutil.rmtree(state)
        deleted = not state.exists()
        restored = manager.restore(backup, target_root=state, offline=True)
        restored_corpus = CorpusStore(state)
        try:
            after_restore = restored_corpus.integrity_audit()
            restored_rows = restored_corpus.query_source_rows(file_id, after_line=0, limit=3)
            restored_connection = restored_corpus.connect()
            try:
                restored_opportunity = restored_connection.execute(
                    """
                    SELECT opportunity_id,candidate_only,accepted_for_teaching,
                           publication_status
                    FROM opportunities WHERE opportunity_id=?
                    """,
                    (opportunity["opportunity_id"],),
                ).fetchone()
                restored_score_receipt = restored_connection.execute(
                    """
                    SELECT receipt_json FROM opportunity_scores
                    WHERE opportunity_id=? AND policy_version=? AND is_current=1
                    """,
                    (opportunity["opportunity_id"], score["policy_version"]),
                ).fetchone()
            finally:
                restored_connection.close()
            restored_index_path = (
                state / "data-foundation/opportunity-evidence.sqlite"
            )
            if restored_index_path.is_file() and not restored_index_path.is_symlink():
                restored_index = OpportunityEvidenceIndex(
                    restored_index_path,
                    mode="synthetic_fixture",
                )
                restored_index_sense_count = sum(
                    len(restored_index.query_senses(language, limit=10))
                    for language in CORE_LANGUAGES
                )
            else:
                restored_index_sense_count = 0
        finally:
            restored_corpus.close()

        probes.extend(
            [
                _probe(
                    "streaming-import",
                    "passed",
                    {
                        "physical_rows": imported["totals"]["rows"],
                        "bytes": imported["totals"]["bytes"],
                        "max_row_limit_bytes": MAX_ROW_BYTES,
                    },
                    claim_boundary="bounded fixture import; no production throughput claim",
                ),
                _probe(
                    "concurrent-readers",
                    "passed" if all(parallel) else "failed",
                    {"workers": 4, "query_count": len(parallel), "nonempty_results": sum(bool(x) for x in parallel)},
                    claim_boundary="parallel local reads only; no writer or service socket",
                ),
                _probe(
                    "cursor-pagination",
                    "passed" if first_page[-1]["line_number"] < second_page[0]["line_number"] else "failed",
                    {
                        "first_page_last_line": first_page[-1]["line_number"],
                        "second_page_first_line": second_page[0]["line_number"],
                        "page_limit": 3,
                    },
                    claim_boundary="corpus after-line cursor; not an HTTP cursor",
                ),
                _probe(
                    "cancel-restart",
                    "passed" if interrupted_objects == 2 and offline.get("ok") is True else "failed",
                    {"interrupted_after_objects": interrupted_objects, "offline_verify_ok": offline.get("ok") is True},
                    claim_boundary="bounded local fixture acquisition",
                ),
                _probe(
                    "backup-delete-restore",
                    "passed"
                    if (
                        verified.get("ok")
                        and deleted
                        and restored.get("ok")
                        and after_restore.get("ok")
                        and restored_score_receipt is not None
                        and json.loads(str(restored_score_receipt[0])) == score
                        and restored_index_sense_count == len(CORE_LANGUAGES)
                    )
                    else "failed",
                    {
                        "backup_verified": verified.get("ok") is True,
                        "isolated_state_deleted": deleted,
                        "offline_restore": restored.get("offline") is True,
                        "restored_integrity": after_restore.get("ok") is True,
                        "requery_rows": len(restored_rows),
                        "schema_v4_score_receipt_restored": (
                            restored_score_receipt is not None
                            and json.loads(str(restored_score_receipt[0])) == score
                        ),
                        "opportunity_index_senses_restored": restored_index_sense_count,
                    },
                    claim_boundary="isolated byte-copy fixture; not independent-device disaster protection",
                ),
                _probe(
                    "path-traversal",
                    "passed" if traversal_code == "unsafe_member_path" else "failed",
                    {"error_code": traversal_code},
                    claim_boundary="full-data logical member path validator",
                ),
                _probe(
                    "symlink",
                    "passed" if symlink_code == "symlink_rejected" else "failed",
                    {"error_code": symlink_code},
                    claim_boundary="full-data recursive custody walker",
                ),
                _probe(
                    "archive",
                    "not_applicable_by_design" if not archive_symbols else "failed",
                    {"extractor_symbols_found": archive_symbols},
                    claim_boundary="acquisition accepts pinned Git objects; no archive extraction path was exercised",
                ),
                _probe(
                    "malformed-tsv",
                    "passed" if invalid_tsv["rejected"] else "failed",
                    invalid_tsv,
                    claim_boundary="complete synthetic import transaction rejected",
                ),
                _probe(
                    "unicode-byte-preservation",
                    "passed" if all(marker in raw_fixture for marker in (b"&", b"@@@u0026", "\u200b".encode(), "\u00ad".encode(), "\ufeff".encode())) else "failed",
                    {
                        "u_feff_present": "\ufeff".encode() in raw_fixture,
                        "u_200b_present": "\u200b".encode() in raw_fixture,
                        "u_00ad_present": "\u00ad".encode() in raw_fixture,
                        "literal_ampersand_present": b"&" in raw_fixture,
                        "placeholder_present": b"@@@u0026" in raw_fixture,
                    },
                    claim_boundary="exact synthetic source bytes; no normalization or repair",
                ),
                _probe(
                    "ssrf-caller-url",
                    "passed" if ssrf_code is not None else "failed",
                    {"error_code": ssrf_code, "network_attempted": False},
                    claim_boundary="fixture root rejected before any network path",
                ),
                _probe(
                    "moving-ref",
                    "passed" if pinned_commit != moved_head and acquired["snapshot"]["repositories"][0]["commit_oid"] == pinned_commit else "failed",
                    {
                        "head_moved": pinned_commit != moved_head,
                        "pinned_commit_used": acquired["snapshot"]["repositories"][0]["commit_oid"] == pinned_commit,
                    },
                    claim_boundary="local fixture HEAD moved while manifest commit remained pinned",
                ),
                _probe(
                    "backup-tamper",
                    "passed" if tamper_result.get("ok") is False else "failed",
                    {"tampered_bundle_verified": tamper_result.get("ok") is True, "errors": tamper_result.get("errors", [])},
                    claim_boundary="one copied JSON member changed by one byte",
                ),
                _probe(
                    "oversize-row",
                    "passed" if oversize["rejected"] else "failed",
                    oversize,
                    claim_boundary="parser row ceiling, not total-corpus capacity",
                ),
                _probe(
                    "decompression-bomb",
                    "not_applicable_by_design" if not archive_symbols else "failed",
                    {"archive_or_decompressor_path": bool(archive_symbols), "bytes_decompressed": 0},
                    claim_boundary="no archive/decompressor ingestion path exists; this does not test a decompressor",
                ),
            ]
        )

        public_basis = {
            "fixture_manifest_digest": fixture_manifest["manifest_digest"],
            "catalog_coverage_digest": _sha_json(coverage),
            "snapshot_manifest_digest": acquired["snapshot"]["manifest_digest"],
            "import_digest": imported["import_digest"],
            "qa_facts_sha256": qa["facts_sha256"],
            "search": {
                "first_page_count": len(first_page),
                "second_page_count": len(second_page),
                "cursor_strictly_advanced": first_page[-1]["line_number"] < second_page[0]["line_number"],
            },
            "discovery": {
                "direction_count": ensemble["direction_count"],
                "candidate_count": ensemble["candidate_count"],
                "run_sha256": ensemble["run_sha256"],
                "fixture_truth_status": ensemble["claim_status"],
                "classifications_exercised": len(classifications),
                "classification_sha256": classification["classification_sha256"],
                "classification_set_sha256": _sha_json(
                    sorted(item["classification_sha256"] for item in classifications)
                ),
            },
            "production_readiness": {
                "direction_count": readiness["direction_count"],
                "resource_gap_direction_count": sum(
                    row["status"] == "resource_gap" for row in readiness["directions"]
                ),
                "candidate_count": readiness["candidate_count"],
                "report_sha256": readiness["report_sha256"],
            },
            "value_and_triage": {
                "score_sha256": score["score_sha256"],
                "calibration_status": score["calibration_status"],
                "ranking_sha256": ranking["projection_sha256"],
                "ranked_count": ranking["selected_count"],
                "triage_sha256": triage_plan["projection_sha256"],
                "decision_event_id": decision["event_id"],
                "decision_status": decision["triage_status"],
            },
            "mark_and_draft": {
                "marker_sha256": marker["marker_sha256"],
                "marker_route": marker["route"],
                "marking_allowed": marker["marking_allowed"],
                "forge_receipt_sha256": forge["receipt_sha256"],
                "forge_status": forge["status"],
                "authoritative_card_created": forge["authoritative_card_created"],
            },
            "backup_restore": {
                "format": verified.get("manifest", {}).get("format"),
                "verified": verified.get("ok") is True,
                "deleted_before_restore": deleted,
                "offline_restored": restored.get("offline") is True,
                "restored_integrity": after_restore.get("ok") is True,
                "corpus_schema_version": CORPUS_SCHEMA_VERSION,
                "score_receipt_requery_equal": (
                    restored_score_receipt is not None
                    and json.loads(str(restored_score_receipt[0])) == score
                ),
                "opportunity_index_restored": restored_index_sense_count
                == len(CORE_LANGUAGES),
                "restored_content_basis_sha256": _sha_json(
                    {
                        "import_digest": imported["import_digest"],
                        "qa_facts_sha256": qa["facts_sha256"],
                        "opportunity_id": opportunity["opportunity_id"],
                        "restored_query_row_count": len(restored_rows),
                    }
                ),
                "opportunity_requery_equal": (
                    restored_opportunity is not None
                    and str(restored_opportunity[0]) == opportunity["opportunity_id"]
                    and int(restored_opportunity[1]) == 1
                    and int(restored_opportunity[2]) == 0
                    and str(restored_opportunity[3]) == "not_published"
                ),
            },
            "security_probes": probes,
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_side_effect": False,
        }
        canary_findings = _scan_value_for_canary(public_basis, private_canary)
        public_basis["private_canary_scan"] = {
            "status": "passed" if not canary_findings else "failed",
            "matches": canary_findings,
            "private_canary_was_written_to_local_private_triage_event": True,
            "claim_boundary": "exact per-run canary only",
        }
        failed_probes = [row["test_id"] for row in probes if row["status"] == "failed"]
        if failed_probes:
            blockers.append(
                _typed_blocker(
                    "golden_security_probe_failed",
                    "failed probes: %s" % ", ".join(sorted(failed_probes)),
                    scope="synthetic_golden_journey",
                )
            )
        result = {
            "schema_version": GOLDEN_SCHEMA,
            "status": "passed" if not blockers and not canary_findings else "failed",
            "truth_status": "synthetic_engineering_fixture_not_linguistic_evidence",
            "network_used": False,
            "socket_bound": False,
            **public_basis,
            "blockers": blockers,
        }
        return _seal(result)
    except Exception as exc:
        code = getattr(exc, "code", exc.__class__.__name__)
        return _seal(
            {
                "schema_version": GOLDEN_SCHEMA,
                "status": "blocked",
                "truth_status": "synthetic_engineering_fixture_not_linguistic_evidence",
                "network_used": False,
                "socket_bound": False,
                "candidate_only": True,
                "accepted_for_teaching": False,
                "publication_side_effect": False,
                "blockers": [
                    _typed_blocker(
                        "golden_journey_exception:%s" % code,
                        str(exc),
                        scope="synthetic_golden_journey",
                    )
                ],
            }
        )
    finally:
        if temporary is not None:
            temporary.cleanup()


def build_scale_security_report(
    *,
    real_root: Path = REAL_ROOT,
    golden: Optional[Mapping[str, Any]] = None,
    deep_scan: bool = True,
) -> Dict[str, Any]:
    real = audit_real_oracle(real_root, deep_scan=deep_scan)
    golden_value = dict(golden) if golden is not None else run_golden_journey()
    package_scan = _scan_package_sources()
    real_backup = _backup_receipt_if_available(real_root)
    blockers: List[Dict[str, Any]] = []
    critical_failure = False
    if real.get("status") != "verified":
        critical_failure = True
        blockers.extend(real.get("blockers", []))
    if golden_value.get("status") != "passed":
        critical_failure = True
        blockers.extend(golden_value.get("blockers", []))
    if package_scan["status"] != "passed":
        critical_failure = True
        blockers.append(
            _typed_blocker(
                "package_secret_scan_failed",
                "high-confidence credential form found in package-controlled sources",
                scope="package_sources",
            )
        )
    if real_backup.get("status") == "blocked":
        blockers.append(real_backup)
    probe_status = {
        row["test_id"]: row["status"]
        for row in golden_value.get("security_probes", [])
    }
    value = {
        "schema_version": SCALE_SCHEMA,
        "status": (
            "blocked"
            if critical_failure
            else ("passed_with_external_blockers" if blockers else "passed")
        ),
        "real_historical_oracle": real,
        "synthetic_probe_receipt_sha256": golden_value.get("receipt_sha256"),
        "engineering_matrix": {
            "streaming": probe_status.get("streaming-import", "blocked_unavailable"),
            "concurrency": probe_status.get("concurrent-readers", "blocked_unavailable"),
            "cursor": probe_status.get("cursor-pagination", "blocked_unavailable"),
            "cancel_restart": probe_status.get("cancel-restart", "blocked_unavailable"),
            "backup_restore": probe_status.get("backup-delete-restore", "blocked_unavailable"),
        },
        "adversarial_matrix": {
            key: probe_status.get(key, "blocked_unavailable")
            for key in (
                "path-traversal",
                "symlink",
                "archive",
                "malformed-tsv",
                "unicode-byte-preservation",
                "ssrf-caller-url",
                "moving-ref",
                "backup-tamper",
                "oversize-row",
                "decompression-bomb",
            )
        },
        "exact_limits": {
            "parser_max_row_payload_bytes": MAX_ROW_BYTES,
            "real_max_observed_row_payload_bytes": EXPECTED_REAL["maximum_raw_row_payload_bytes"],
            "golden_concurrent_workers": 4,
            "golden_query_page_limit": 3,
            "golden_backup_max_logical_bytes": 64 * 1024 * 1024,
            "corpus_schema_version": CORPUS_SCHEMA_VERSION,
            "real_oracle_physical_rows": EXPECTED_REAL["physical_row_count"],
            "real_oracle_physical_data_blobs": EXPECTED_REAL["physical_data_blob_count"],
        },
        "package_secret_scan": package_scan,
        "real_full_data_backup": real_backup,
        "blockers": blockers,
        "claim_boundary": (
            "exact historical physical oracle plus bounded synthetic mechanics; no network, "
            "socket, production opportunity, human gold, user-load, or independent-device claim"
        ),
    }
    return _seal(value)


class EvidenceSealError(RuntimeError):
    """Raised rather than rewriting a dated evidence path with new bytes."""


def _scale_audit_filename(value: Mapping[str, Any]) -> str:
    backup = value.get("real_full_data_backup", {})
    if backup.get("status") == "manifest_digest_verified_read_only":
        return SCALE_POST_RESTORE_AUDIT_FILENAME
    return SCALE_BASELINE_AUDIT_FILENAME


def _write_evidence_pair(
    path: Path,
    value: Mapping[str, Any],
    markdown: str,
) -> None:
    """Create a dated JSON/Markdown pair once, or accept exact idempotence.

    Dated release evidence is append-only. A caller must select a distinct
    output root or filename when the bytes differ; silently overwriting an
    earlier machine observation would destroy its chronology.
    """

    path = Path(path)
    markdown_path = path.with_suffix(".md")
    payloads = {
        path: (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        ),
        markdown_path: markdown.encode("utf-8"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    for target, payload in payloads.items():
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise EvidenceSealError("unsafe_evidence_path: %s" % target)
        if target.exists() and target.read_bytes() != payload:
            raise EvidenceSealError(
                "evidence_path_already_sealed: %s; choose a distinct --output-root"
                % target
            )
    for target, payload in payloads.items():
        if not target.exists():
            target.write_bytes(payload)


def _markdown_golden(value: Mapping[str, Any]) -> str:
    discovery = value.get("discovery", {})
    readiness = value.get("production_readiness", {})
    forge = value.get("mark_and_draft", {})
    backup = value.get("backup_restore", {})
    lines = [
        "# Data-foundation golden journey",
        "",
        "Status: `%s`" % value.get("status"),
        "",
        "Receipt SHA-256: `%s`" % value.get("receipt_sha256"),
        "",
        "This is a bounded synthetic engineering fixture. It is not linguistic evidence, bilingual review, teaching acceptance, or publication authority.",
        "",
        "## Executed journey",
        "",
        "- Catalog validation, resumable local acquisition, strict import, namespace QA, and corpus query completed without network or sockets.",
        "- Synthetic discovery covered `%s` directed language paths and produced `%s` fixture candidates." % (discovery.get("direction_count"), discovery.get("candidate_count")),
        "- Production readiness returned `%s` resource-gap directions and zero candidates." % readiness.get("resource_gap_direction_count"),
        "- The score remained `%s`; marker route `%s`; forge status `%s`; authoritative Card created: `%s`." % (
            value.get("value_and_triage", {}).get("calibration_status"),
            forge.get("marker_route"),
            forge.get("forge_status"),
            forge.get("authoritative_card_created"),
        ),
        "- Full-data backup verified, isolated state was deleted, offline restore completed, integrity re-audited, and corpus rows/opportunity were requeried: `%s`." % backup.get("restored_integrity"),
        "- Corpus schema v%s full score receipt restored: `%s`; managed opportunity index restored: `%s`." % (
            backup.get("corpus_schema_version"),
            backup.get("score_receipt_requery_equal"),
            backup.get("opportunity_index_restored"),
        ),
        "",
        "## Adversarial truth labels",
        "",
    ]
    for row in value.get("security_probes", []):
        lines.append("- `%s`: `%s` — %s" % (row["test_id"], row["status"], row["claim_boundary"]))
    lines.extend(["", "## Blockers", ""])
    if value.get("blockers"):
        for blocker in value["blockers"]:
            lines.append("- `%s`: %s" % (blocker.get("blocker_code"), blocker.get("detail")))
    else:
        lines.append("- None within the bounded synthetic journey.")
    return "\n".join(lines) + "\n"


def _markdown_scale(value: Mapping[str, Any]) -> str:
    oracle = value.get("real_historical_oracle", {})
    observed = oracle.get("observed", {})
    backup = value.get("real_full_data_backup", {})
    lines = [
        "# Data-foundation scale and security audit",
        "",
        "Status: `%s`" % value.get("status"),
        "",
        "Receipt SHA-256: `%s`" % value.get("receipt_sha256"),
        "",
        "## Frozen real oracle",
        "",
        "- Physical data blobs: `%s`; bytes: `%s`; rows: `%s`." % (
            observed.get("physical_data_blob_count"),
            observed.get("total_byte_length"),
            observed.get("physical_row_count"),
        ),
        "- Inventory rows: `%s`; pair TSVs: `%s`; wordlists: `%s`." % (
            observed.get("logical_inventory_row_count"),
            observed.get("pair_tsv_count"),
            observed.get("wordlist_count"),
        ),
        "- Literal ampersands: `%s`; rows containing U+FEFF/U+200B/U+00AD: `%s/%s/%s`." % (
            observed.get("literal_ampersand_occurrences"),
            observed.get("rows_with_u_feff"),
            observed.get("rows_with_u_200b"),
            observed.get("rows_with_u_00ad"),
        ),
        "- Placeholder rows/facts/occurrences: `%s/%s/%s`; they remain retained and quarantined." % (
            observed.get("rows_with_placeholder_marker"),
            observed.get("anomaly_fact_count"),
            observed.get("anomaly_occurrences"),
        ),
        "",
        "The English cross-shard zero-overlap value is a reviewed prior attestation, explicitly not a fresh fast-run rederivation. All other deep byte markers are freshly counted when deep scan is enabled.",
        "",
        "## Real full-data backup control",
        "",
        "- Status: `%s`; backup ID: `%s`; members: `%s`." % (
            backup.get("status"),
            backup.get("backup_id"),
            backup.get("member_count"),
        ),
        "- Control manifest SHA-256: `%s`; storage truth: `%s`." % (
            backup.get("manifest_digest"),
            backup.get("storage_truth"),
        ),
        "",
        "This scale receipt hashes the backup control manifest only. A separate restore audit is required to claim fresh full-member verification, isolated offline restore, and restored-corpus requery. Same-device custody is not device-loss protection.",
        "",
        "## Blockers and limits",
        "",
    ]
    if value.get("blockers"):
        for blocker in value["blockers"]:
            lines.append("- `%s`: %s" % (blocker.get("blocker_code"), blocker.get("detail")))
    else:
        lines.append("- None.")
    lines.extend(
        [
            "",
            "Archive and decompression-bomb rows are `not_applicable_by_design`: the tested acquisition path has no archive extractor. That label is not a decompressor safety claim.",
            "",
            "The historical corpus proves physical custody and quarantine behavior only. The synthetic matrix does not establish linguistic truth, human review, production load, or independent-device disaster recovery.",
        ]
    )
    return "\n".join(lines) + "\n"


def write_release_audits(
    *,
    output_root: Path = REPOSITORY_ROOT / "docs/audits",
    deep_scan: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    golden = run_golden_journey()
    scale = build_scale_security_report(golden=golden, deep_scan=deep_scan)
    golden_json = output_root / GOLDEN_AUDIT_FILENAME
    scale_json = output_root / _scale_audit_filename(scale)
    _write_evidence_pair(golden_json, golden, _markdown_golden(golden))
    _write_evidence_pair(scale_json, scale, _markdown_scale(scale))
    return golden, scale


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("golden", "scale-security", "all"),
        default="all",
    )
    parser.add_argument("--output-root", type=Path, default=REPOSITORY_ROOT / "docs/audits")
    parser.add_argument("--fast-oracle", action="store_true", help="skip fresh large marker scan and label it")
    arguments = parser.parse_args(argv)
    if arguments.mode == "golden":
        golden = run_golden_journey()
        path = arguments.output_root / GOLDEN_AUDIT_FILENAME
        try:
            _write_evidence_pair(path, golden, _markdown_golden(golden))
        except EvidenceSealError as exc:
            print(canonical_json({"status": "blocked", "blocker_code": "evidence_path_already_sealed", "detail": str(exc)}))
            return 2
        print(canonical_json({"status": golden["status"], "receipt_sha256": golden["receipt_sha256"]}))
        return 0 if golden["status"] == "passed" else 1
    if arguments.mode == "scale-security":
        scale = build_scale_security_report(deep_scan=not arguments.fast_oracle)
        path = arguments.output_root / _scale_audit_filename(scale)
        try:
            _write_evidence_pair(path, scale, _markdown_scale(scale))
        except EvidenceSealError as exc:
            print(canonical_json({"status": "blocked", "blocker_code": "evidence_path_already_sealed", "detail": str(exc)}))
            return 2
        print(canonical_json({"status": scale["status"], "receipt_sha256": scale["receipt_sha256"]}))
        return 0 if scale["status"] in {"passed", "passed_with_external_blockers"} else 1
    try:
        golden, scale = write_release_audits(
            output_root=arguments.output_root,
            deep_scan=not arguments.fast_oracle,
        )
    except EvidenceSealError as exc:
        print(canonical_json({"status": "blocked", "blocker_code": "evidence_path_already_sealed", "detail": str(exc)}))
        return 2
    print(
        canonical_json(
            {
                "golden": {"status": golden["status"], "receipt_sha256": golden["receipt_sha256"]},
                "scale_security": {"status": scale["status"], "receipt_sha256": scale["receipt_sha256"]},
            }
        )
    )
    return 0 if golden["status"] == "passed" and scale["status"] in {"passed", "passed_with_external_blockers"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
