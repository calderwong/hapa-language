"""Dedicated, deterministic local corpus storage for Hapa Language.

Bulk lexical observations are not Hapa events.  They live in an independently
migrated SQLite database below ``STATE_ROOT/corpus``.  Exact source text bytes
are identity evidence; NFC and search values are derived, rebuildable aliases.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .events import canonical_json
from .data_contracts import (
    CORPUS_ELIGIBILITY,
    CORPUS_EVIDENCE_KINDS,
    OPPORTUNITY_REVIEW_STATES,
    OPPORTUNITY_TRUTH_STATES,
    TARGET_REALIZATIONS,
    validate_expression_opportunity,
)
from .contracts import ContractError
from .storage import (
    StorageError,
    _absolute_without_final_resolution,
    _canonical_pinned_state_root,
    _directory_open_flags,
    _file_open_flags,
    _open_state_root,
    _same_object,
)


CORPUS_APPLICATION_ID = 0x484C4352  # "HLCR"
CORPUS_SCHEMA_VERSION = 5
CORPUS_DATABASE_NAME = "corpus.sqlite3"
DEFAULT_BUSY_TIMEOUT_MS = 5000
MAX_BUSY_TIMEOUT_MS = 2_147_483_647
OPERATOR_GATED_MIGRATIONS = frozenset({5})
DEFAULT_QUERY_LIMIT = 50
MAX_QUERY_LIMIT = 500
MAX_AUDIT_ERROR_SAMPLES = 100
SQLITE_BUSY_CODE = getattr(sqlite3, "SQLITE_BUSY", 5)
SQLITE_LOCKED_CODE = getattr(sqlite3, "SQLITE_LOCKED", 6)
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
CONTRACT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
CORPUS_EDGE_TRUTH_STATES = frozenset(
    {"source_observation", "quarantined_source_observation", "coverage_unknown"}
)


class CorpusError(RuntimeError):
    """Raised when corpus custody, migration, or deterministic data fails."""


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def wikidict_import_digest(receipt: Mapping[str, Any]) -> str:
    """Digest stable import content while leaving exact custody separately bound.

    The acquisition receipt digest includes acquisition timestamps.  Those are
    retained in the terminal import receipt and its SHA-256, but are excluded
    from this content/parser identity so an identical verified snapshot imported
    in a fresh state has the same import digest.
    """

    if not isinstance(receipt, Mapping):
        raise CorpusError("WikiDict import receipt must be a mapping")
    basis = dict(receipt)
    basis.pop("import_digest", None)
    acquisition = basis.get("acquisition")
    if not isinstance(acquisition, Mapping):
        raise CorpusError("WikiDict import receipt acquisition is invalid")
    basis["acquisition"] = {
        key: value
        for key, value in acquisition.items()
        if key != "receipt_sha256"
    }
    return _sha256(canonical_json(basis).encode("utf-8"))


def _require_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CorpusError("%s must be a non-empty string without NUL" % field)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CorpusError("%s must be valid UTF-8 text" % field) from exc
    return value


def _require_language(value: Any, field: str = "language") -> str:
    language = _require_text(value, field)
    if LANGUAGE_RE.fullmatch(language) is None:
        raise CorpusError("%s must be a BCP-47-shaped language tag" % field)
    return language.lower()


def _require_digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or DIGEST_RE.fullmatch(value) is None:
        raise CorpusError("%s must be a lowercase SHA-256 digest" % field)
    return value


def _require_contract_id(value: Any, field: str) -> str:
    identifier = _require_text(value, field)
    if CONTRACT_ID_RE.fullmatch(identifier) is None:
        raise CorpusError("%s must be a canonical contract identifier" % field)
    return identifier


def _require_nonnegative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CorpusError("%s must be a non-negative integer" % field)
    return value


def _require_choice(value: Any, field: str, choices: Iterable[str]) -> str:
    selected = _require_text(value, field)
    if selected not in choices:
        raise CorpusError("%s has an unsupported value" % field)
    return selected


def _bounded_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QUERY_LIMIT:
        raise CorpusError("limit must be between 1 and %d" % MAX_QUERY_LIMIT)
    return value


def _canonical_json_value(value: Any, field: str) -> str:
    try:
        encoded = canonical_json(value)
        encoded.encode("utf-8")
        return encoded
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise CorpusError("%s must be finite valid UTF-8 JSON" % field) from exc


def _canonical_mapping(value: Any, field: str) -> str:
    if not isinstance(value, Mapping):
        raise CorpusError("%s must be a JSON object" % field)
    return _canonical_json_value(dict(value), field)


def _optional_record_id(value: Mapping[str, Any], field: str, derived: str) -> str:
    supplied = value.get(field)
    return derived if supplied is None else _require_text(supplied, field)


def _stable_digest(domain: str, parts: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    marker = domain.encode("ascii")
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    for part in parts:
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def stable_id(kind: str, *parts: Union[str, bytes, int]) -> str:
    kind = _require_text(kind, "kind")
    values: List[bytes] = []
    for part in parts:
        if isinstance(part, bytes):
            values.append(part)
        elif isinstance(part, bool) or not isinstance(part, (str, int)):
            raise CorpusError("stable identity parts must be text, bytes, or integers")
        else:
            try:
                values.append(str(part).encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise CorpusError(
                    "stable identity text parts must be valid UTF-8"
                ) from exc
    return "urn:hapa:language:corpus:%s:sha256:%s" % (
        kind,
        _stable_digest("hapa.language.corpus.%s.v1" % kind, values),
    )


def title_identity(language: str, display_text: str) -> Dict[str, Any]:
    language = _require_language(language)
    display_text = _require_text(display_text, "display_text")
    try:
        display_utf8 = display_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CorpusError("display_text must be valid UTF-8 text") from exc
    nfc_text = unicodedata.normalize("NFC", display_text)
    search_alias = unicodedata.normalize("NFC", nfc_text.casefold())
    return {
        "title_id": stable_id("title", language, display_utf8),
        "language": language,
        "display_text": display_text,
        "display_utf8": display_utf8,
        "display_sha256": _sha256(display_utf8),
        "nfc_text": nfc_text,
        "search_alias": search_alias,
    }


def _normalize_opportunity_contract(value: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        canonical = validate_expression_opportunity(value)
    except ContractError as exc:
        raise CorpusError(
            "opportunity contract rejected: %s" % exc.code
        ) from exc
    canonical["opportunity_id"] = _require_contract_id(
        canonical["opportunity_id"], "opportunity_id"
    )
    canonical["source_lexical_sense_id"] = _require_contract_id(
        canonical["source_lexical_sense_id"], "source_lexical_sense_id"
    )
    canonical["source_language"] = _require_language(
        canonical["source_language"], "source_language"
    )
    canonical["target_language"] = _require_language(
        canonical["target_language"], "target_language"
    )
    for field in (
        "snapshot_ids",
        "signal_ids",
        "lexical_evidence_ids",
        "usage_evidence_ids",
        "counterevidence_ids",
    ):
        canonical[field] = [
            _require_contract_id(item, field) for item in canonical[field]
        ]
    canonical["evidence_obligations"] = [
        _require_text(item, "evidence_obligations")
        for item in canonical["evidence_obligations"]
    ]
    return canonical


CORPUS_SCHEMA_V1 = r"""
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    migration_sha256 TEXT NOT NULL UNIQUE,
    schema_sha256 TEXT NOT NULL
);

CREATE TABLE datasets (
    dataset_id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL UNIQUE,
    catalog_id TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    artifact_manifest_sha256 TEXT NOT NULL,
    license_identifier TEXT NOT NULL,
    acquisition_status TEXT NOT NULL CHECK (acquisition_status IN ('planned','partial','verified','quarantined','retired')),
    extensions_json TEXT NOT NULL
);

CREATE TABLE dataset_files (
    file_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    artifact_sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    artifact_kind TEXT NOT NULL,
    source_language TEXT,
    target_language TEXT,
    source_revision TEXT NOT NULL,
    byte_length INTEGER NOT NULL CHECK (byte_length >= 0),
    row_count INTEGER CHECK (row_count IS NULL OR row_count >= 0),
    license_identifier TEXT NOT NULL,
    CHECK (source_language IS NULL OR target_language IS NULL OR source_language <> target_language),
    UNIQUE (dataset_id, source_path),
    UNIQUE (file_id, dataset_id),
    UNIQUE (file_id, dataset_id, source_language, target_language)
);

CREATE TABLE import_runs (
    import_run_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    receipt_sha256 TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('verified','rejected','quarantined','cancelled')),
    imported_rows INTEGER NOT NULL CHECK (imported_rows >= 0),
    rejected_rows INTEGER NOT NULL CHECK (rejected_rows >= 0),
    receipt_json TEXT NOT NULL
);

CREATE TABLE titles (
    title_id TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    display_text TEXT NOT NULL,
    display_utf8 BLOB NOT NULL,
    display_sha256 TEXT NOT NULL,
    nfc_text TEXT NOT NULL,
    namespace INTEGER NOT NULL,
    CHECK (namespace >= 0),
    CHECK (CAST(display_text AS BLOB) = display_utf8),
    UNIQUE (language, display_sha256),
    UNIQUE (title_id, language)
);

CREATE TABLE title_aliases (
    alias_id TEXT PRIMARY KEY,
    title_id TEXT NOT NULL REFERENCES titles(title_id),
    language TEXT NOT NULL,
    alias_kind TEXT NOT NULL CHECK (alias_kind IN ('nfc','search','source_alias','redirect','transliteration')),
    alias_text TEXT NOT NULL,
    alias_nfc TEXT NOT NULL,
    search_text TEXT NOT NULL,
    UNIQUE (title_id, alias_kind, alias_text),
    FOREIGN KEY (title_id, language) REFERENCES titles(title_id, language)
);

CREATE TABLE title_observations (
    observation_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    file_id TEXT NOT NULL,
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    title_id TEXT NOT NULL REFERENCES titles(title_id),
    raw_row_sha256 TEXT NOT NULL,
    eligibility TEXT NOT NULL CHECK (eligibility IN (
        'eligible_namespace_zero','quarantined_non_main_namespace',
        'quarantined_corrupt_source','quarantined_conflict',
        'unknown_namespace','ineligible_resource_gap'
    )),
    truth_status TEXT NOT NULL CHECK (truth_status IN (
        'source_observation','quarantined_source_observation','coverage_unknown'
    )),
    UNIQUE (file_id, line_number, title_id),
    FOREIGN KEY (file_id, dataset_id) REFERENCES dataset_files(file_id, dataset_id)
);

CREATE TABLE directed_edges (
    edge_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    file_id TEXT NOT NULL,
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    source_title_id TEXT NOT NULL,
    target_title_id TEXT NOT NULL,
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    evidence_kind TEXT NOT NULL CHECK (evidence_kind IN (
        'interwiki_title_alignment','monolingual_title_membership',
        'lexical_sense_mapping','usage_attestation',
        'parallel_context_attestation','human_annotation'
    )),
    eligibility TEXT NOT NULL CHECK (eligibility IN (
        'eligible_namespace_zero','quarantined_non_main_namespace',
        'quarantined_corrupt_source','quarantined_conflict',
        'unknown_namespace','ineligible_resource_gap'
    )),
    truth_status TEXT NOT NULL CHECK (truth_status IN (
        'source_observation','quarantined_source_observation','coverage_unknown'
    )),
    raw_row_sha256 TEXT NOT NULL,
    CHECK (source_language <> target_language),
    UNIQUE (file_id, line_number, source_title_id, target_title_id),
    FOREIGN KEY (file_id, dataset_id, source_language, target_language)
        REFERENCES dataset_files(file_id, dataset_id, source_language, target_language),
    FOREIGN KEY (source_title_id, source_language)
        REFERENCES titles(title_id, language),
    FOREIGN KEY (target_title_id, target_language)
        REFERENCES titles(title_id, language)
);

CREATE TABLE rejects (
    reject_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    file_id TEXT,
    line_number INTEGER CHECK (line_number IS NULL OR line_number >= 1),
    reason_code TEXT NOT NULL,
    raw_row_sha256 TEXT NOT NULL,
    details_json TEXT NOT NULL,
    FOREIGN KEY (file_id, dataset_id) REFERENCES dataset_files(file_id, dataset_id)
);

CREATE TABLE coverage_projections (
    coverage_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id),
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    method_version TEXT NOT NULL,
    eligible_rows INTEGER NOT NULL CHECK (eligible_rows >= 0),
    quarantined_rows INTEGER NOT NULL CHECK (quarantined_rows >= 0),
    source_titles INTEGER NOT NULL CHECK (source_titles >= 0),
    target_titles INTEGER NOT NULL CHECK (target_titles >= 0),
    coverage_basis_points INTEGER CHECK (coverage_basis_points BETWEEN 0 AND 10000),
    projection_sha256 TEXT NOT NULL,
    CHECK (source_language <> target_language),
    UNIQUE (dataset_id, source_language, target_language, method_version)
);

CREATE TABLE coverage_pairs (
    coverage_id TEXT NOT NULL REFERENCES coverage_projections(coverage_id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    PRIMARY KEY (coverage_id, status)
);

CREATE TABLE opportunities (
    opportunity_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL CHECK (schema_version = 'hapa.language.expression-opportunity.v1'),
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    source_lexical_sense_id TEXT NOT NULL,
    target_realization TEXT NOT NULL CHECK (target_realization IN (
        'exact_lexeme','lexicalized_mwe','broader','narrower','partial_overlap',
        'target_colexifies_senses','productive_morphology_or_grammar',
        'free_paraphrase','borrowing_or_transliteration',
        'culture_referential_lacuna','no_evidence','resource_gap'
    )),
    snapshot_ids_json TEXT NOT NULL,
    signal_ids_json TEXT NOT NULL,
    lexical_evidence_ids_json TEXT NOT NULL,
    usage_evidence_ids_json TEXT NOT NULL,
    counterevidence_ids_json TEXT NOT NULL,
    evidence_obligations_json TEXT NOT NULL,
    method TEXT NOT NULL,
    method_version TEXT NOT NULL,
    truth_status TEXT NOT NULL CHECK (truth_status IN (
        'mapping_gap_candidate','lexical_gap_hypothesis',
        'reviewed_expression_opportunity','resource_gap'
    )),
    review_status TEXT NOT NULL CHECK (review_status IN (
        'unreviewed','evidence_pending','bilingual_review_required',
        'bilingual_reviewed_candidate','adjudication_required'
    )),
    evidence_sha256 TEXT NOT NULL,
    lineage_sha256 TEXT NOT NULL,
    candidate_only INTEGER NOT NULL CHECK (candidate_only = 1),
    accepted_for_teaching INTEGER NOT NULL CHECK (accepted_for_teaching = 0),
    publication_status TEXT NOT NULL CHECK (publication_status = 'not_published'),
    extensions_json TEXT NOT NULL,
    CHECK (source_language <> target_language)
);

CREATE TABLE opportunity_scores (
    opportunity_id TEXT NOT NULL REFERENCES opportunities(opportunity_id) ON DELETE CASCADE,
    policy_version TEXT NOT NULL,
    total_basis_points INTEGER NOT NULL CHECK (total_basis_points BETWEEN 0 AND 10000),
    uncertainty_basis_points INTEGER NOT NULL CHECK (uncertainty_basis_points BETWEEN 0 AND 10000),
    components_json TEXT NOT NULL,
    score_sha256 TEXT NOT NULL,
    is_current INTEGER NOT NULL CHECK (is_current IN (0,1)),
    PRIMARY KEY (opportunity_id, policy_version)
);

CREATE TABLE opportunity_triage_inputs (
    opportunity_id TEXT PRIMARY KEY REFERENCES opportunities(opportunity_id) ON DELETE CASCADE,
    decision_event_id TEXT NOT NULL,
    decision_version INTEGER NOT NULL CHECK (decision_version >= 1),
    triage_status TEXT NOT NULL,
    decision_sha256 TEXT NOT NULL,
    privacy_class TEXT NOT NULL CHECK (privacy_class = 'local_private'),
    export_class TEXT NOT NULL CHECK (export_class = 'never')
);

CREATE TABLE opportunity_current (
    opportunity_id TEXT PRIMARY KEY REFERENCES opportunities(opportunity_id) ON DELETE CASCADE,
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    method TEXT NOT NULL,
    truth_status TEXT NOT NULL,
    review_status TEXT NOT NULL,
    triage_status TEXT NOT NULL,
    score_basis_points INTEGER,
    uncertainty_basis_points INTEGER,
    rank_position INTEGER NOT NULL CHECK (rank_position >= 1)
);

CREATE TABLE projection_metadata (
    projection_name TEXT PRIMARY KEY,
    algorithm_version TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    projection_sha256 TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0)
);

CREATE INDEX titles_language_display_idx
    ON titles (language, display_text, title_id);
CREATE INDEX title_aliases_language_alias_idx
    ON title_aliases (language, search_text, title_id);
CREATE INDEX edges_pair_source_idx
    ON directed_edges (source_language, target_language, source_title_id, edge_id);
CREATE INDEX edges_source_neighborhood_idx
    ON directed_edges (source_title_id, target_language, target_title_id, edge_id);
CREATE INDEX edges_target_neighborhood_idx
    ON directed_edges (target_title_id, source_language, source_title_id, edge_id);
CREATE INDEX opportunities_pair_method_idx
    ON opportunities (source_language, target_language, method, opportunity_id);
CREATE UNIQUE INDEX opportunity_scores_one_current_idx
    ON opportunity_scores (opportunity_id) WHERE is_current = 1;
CREATE INDEX opportunity_current_pair_score_idx
    ON opportunity_current (source_language, target_language, score_basis_points DESC, opportunity_id);
CREATE INDEX opportunity_current_method_score_idx
    ON opportunity_current (method, score_basis_points DESC, opportunity_id);
CREATE INDEX opportunity_current_triage_score_idx
    ON opportunity_current (triage_status, score_basis_points DESC, opportunity_id);
"""


IMMUTABLE_TABLES = (
    "datasets",
    "dataset_files",
    "import_runs",
    "titles",
    "title_aliases",
    "title_observations",
    "directed_edges",
    "rejects",
    "opportunities",
)

CORPUS_TRIGGER_V1 = "\n".join(
    "CREATE TRIGGER {0}_no_update BEFORE UPDATE ON {0} BEGIN SELECT RAISE(ABORT, '{0} is immutable'); END;\n"
    "CREATE TRIGGER {0}_no_delete BEFORE DELETE ON {0} BEGIN SELECT RAISE(ABORT, '{0} is immutable'); END;".format(table)
    for table in IMMUTABLE_TABLES
)

CORPUS_TRIGGER_V1 += r"""
CREATE TRIGGER title_observations_language_guard
BEFORE INSERT ON title_observations
WHEN NOT EXISTS (
    SELECT 1
    FROM titles AS t
    JOIN dataset_files AS f
      ON f.file_id = NEW.file_id AND f.dataset_id = NEW.dataset_id
    WHERE t.title_id = NEW.title_id
      AND (t.language = f.source_language OR t.language = f.target_language)
)
BEGIN
    SELECT RAISE(ABORT, 'title observation language is outside its source file');
END;
CREATE TRIGGER opportunity_scores_no_content_update
BEFORE UPDATE OF opportunity_id,policy_version,total_basis_points,
                 uncertainty_basis_points,components_json,score_sha256
ON opportunity_scores
BEGIN
    SELECT RAISE(ABORT, 'opportunity score evidence is immutable');
END;
CREATE TRIGGER opportunity_scores_no_delete
BEFORE DELETE ON opportunity_scores
BEGIN
    SELECT RAISE(ABORT, 'opportunity score evidence is immutable');
END;
"""

CORPUS_SCHEMA_V2 = r"""
ALTER TABLE dataset_files ADD COLUMN artifact_id TEXT;
ALTER TABLE dataset_files ADD COLUMN git_blob_oid TEXT CHECK (
    git_blob_oid IS NULL OR (
        length(git_blob_oid) = 40 AND
        git_blob_oid NOT GLOB '*[^0-9a-f]*'
    )
);

CREATE UNIQUE INDEX datasets_id_snapshot_idx
    ON datasets (dataset_id, snapshot_id);
CREATE UNIQUE INDEX import_runs_id_dataset_idx
    ON import_runs (import_run_id, dataset_id);

CREATE TABLE import_authorities (
    import_run_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    acquisition_job_id TEXT NOT NULL,
    acquisition_receipt_sha256 TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    snapshot_manifest_sha256 TEXT NOT NULL,
    source_manifest_sha256 TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    truth_boundary TEXT NOT NULL CHECK (
        truth_boundary = 'interwiki_title_alignment_not_lexical_equivalence'
    ),
    import_digest TEXT NOT NULL UNIQUE,
    UNIQUE (
        import_run_id,dataset_id,acquisition_job_id,
        acquisition_receipt_sha256,snapshot_id,parser_version
    ),
    FOREIGN KEY (dataset_id, snapshot_id)
        REFERENCES datasets(dataset_id, snapshot_id),
    FOREIGN KEY (import_run_id, dataset_id)
        REFERENCES import_runs(import_run_id, dataset_id)
);

CREATE TABLE file_imports (
    file_import_id TEXT PRIMARY KEY,
    import_run_id TEXT NOT NULL REFERENCES import_runs(import_run_id),
    dataset_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    acquisition_job_id TEXT NOT NULL,
    acquisition_receipt_sha256 TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    row_format TEXT NOT NULL CHECK (row_format IN ('pair_tsv','wordlist')),
    source_language TEXT NOT NULL,
    target_language TEXT,
    artifact_sha256 TEXT NOT NULL,
    source_path TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    git_blob_oid TEXT NOT NULL CHECK (
        length(git_blob_oid) = 40 AND
        git_blob_oid NOT GLOB '*[^0-9a-f]*'
    ),
    source_revision TEXT NOT NULL,
    license_identifier TEXT NOT NULL,
    semantic_status TEXT NOT NULL CHECK (semantic_status IN (
        'interwiki_title_alignment_only','monolingual_title_membership_only'
    )),
    namespace_status TEXT NOT NULL CHECK (namespace_status = 'unknown_namespace'),
    byte_length INTEGER NOT NULL CHECK (byte_length >= 0),
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    observation_rows INTEGER NOT NULL CHECK (observation_rows >= 0),
    duplicate_rows INTEGER NOT NULL CHECK (duplicate_rows >= 0),
    conflict_rows INTEGER NOT NULL CHECK (conflict_rows >= 0),
    anomaly_rows INTEGER NOT NULL CHECK (anomaly_rows >= 0),
    semantic_quarantine_rows INTEGER NOT NULL CHECK (semantic_quarantine_rows >= 0),
    row_stream_sha256 TEXT NOT NULL,
    classification_sha256 TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('verified','verified_with_quarantine')),
    CHECK (source_language <> target_language OR target_language IS NULL),
    CHECK (
        (row_format = 'pair_tsv' AND target_language IS NOT NULL AND
            semantic_status = 'interwiki_title_alignment_only') OR
        (row_format = 'wordlist' AND target_language IS NULL AND
            semantic_status = 'monolingual_title_membership_only')
    ),
    CHECK (row_count = observation_rows + duplicate_rows + conflict_rows),
    CHECK (anomaly_rows <= row_count),
    CHECK (semantic_quarantine_rows <= row_count),
    UNIQUE (file_id, parser_version),
    UNIQUE (file_import_id, dataset_id, file_id),
    FOREIGN KEY (file_id, dataset_id) REFERENCES dataset_files(file_id, dataset_id),
    FOREIGN KEY (
        import_run_id,dataset_id,acquisition_job_id,
        acquisition_receipt_sha256,snapshot_id,parser_version
    ) REFERENCES import_authorities(
        import_run_id,dataset_id,acquisition_job_id,
        acquisition_receipt_sha256,snapshot_id,parser_version
    )
);

CREATE TABLE source_rows (
    source_row_id TEXT PRIMARY KEY,
    file_import_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    byte_offset INTEGER NOT NULL CHECK (byte_offset >= 0),
    raw_row_bytes BLOB NOT NULL CHECK (length(raw_row_bytes) >= 1),
    raw_row_sha256 TEXT NOT NULL,
    line_terminated INTEGER NOT NULL CHECK (line_terminated IN (0,1)),
    row_kind TEXT NOT NULL CHECK (row_kind IN ('pair','wordlist')),
    source_language TEXT NOT NULL,
    target_language TEXT,
    source_text_utf8 BLOB NOT NULL CHECK (length(source_text_utf8) >= 1),
    source_text_sha256 TEXT NOT NULL,
    target_text_utf8 BLOB,
    target_text_sha256 TEXT,
    classification TEXT NOT NULL CHECK (classification IN (
        'source_observation','exact_duplicate','quarantined_source_conflict'
    )),
    duplicate_of_line_number INTEGER,
    conflict_group_sha256 TEXT,
    anomaly_status TEXT NOT NULL CHECK (anomaly_status IN (
        'none','corrupt_placeholder_u0026'
    )),
    semantic_eligibility TEXT NOT NULL CHECK (semantic_eligibility IN (
        'namespace_review_required','quarantined_source_conflict',
        'quarantined_corrupt_placeholder',
        'quarantined_conflict_and_corrupt_placeholder'
    )),
    namespace_status TEXT NOT NULL CHECK (namespace_status = 'unknown_namespace'),
    semantic_status TEXT NOT NULL CHECK (semantic_status IN (
        'interwiki_title_alignment_only','monolingual_title_membership_only'
    )),
    CHECK (source_language <> target_language OR target_language IS NULL),
    CHECK (
        (row_kind = 'pair' AND target_language IS NOT NULL
             AND target_text_utf8 IS NOT NULL AND target_text_sha256 IS NOT NULL
             AND semantic_status = 'interwiki_title_alignment_only') OR
        (row_kind = 'wordlist' AND target_language IS NULL
             AND target_text_utf8 IS NULL AND target_text_sha256 IS NULL
             AND semantic_status = 'monolingual_title_membership_only')
    ),
    CHECK (
        (classification <> 'quarantined_source_conflict' AND
             anomaly_status = 'none' AND
             semantic_eligibility = 'namespace_review_required') OR
        (classification = 'quarantined_source_conflict' AND
             anomaly_status = 'none' AND
             semantic_eligibility = 'quarantined_source_conflict') OR
        (classification <> 'quarantined_source_conflict' AND
             anomaly_status = 'corrupt_placeholder_u0026' AND
             semantic_eligibility = 'quarantined_corrupt_placeholder') OR
        (classification = 'quarantined_source_conflict' AND
             anomaly_status = 'corrupt_placeholder_u0026' AND
             semantic_eligibility = 'quarantined_conflict_and_corrupt_placeholder')
    ),
    CHECK (duplicate_of_line_number IS NULL OR
           (duplicate_of_line_number >= 1 AND duplicate_of_line_number < line_number)),
    CHECK (
        (classification = 'source_observation' AND duplicate_of_line_number IS NULL
             AND conflict_group_sha256 IS NULL) OR
        (classification = 'exact_duplicate' AND duplicate_of_line_number IS NOT NULL
             AND conflict_group_sha256 IS NULL) OR
        (classification = 'quarantined_source_conflict'
             AND conflict_group_sha256 IS NOT NULL)
    ),
    UNIQUE (file_import_id, line_number),
    FOREIGN KEY (file_import_id, dataset_id, file_id)
        REFERENCES file_imports(file_import_id, dataset_id, file_id),
    FOREIGN KEY (file_id, dataset_id) REFERENCES dataset_files(file_id, dataset_id)
);

CREATE INDEX file_imports_dataset_file_idx
    ON file_imports (dataset_id, file_id, parser_version);
CREATE UNIQUE INDEX source_rows_file_line_idx
    ON source_rows (file_id, line_number);
CREATE INDEX source_rows_file_raw_idx
    ON source_rows (file_id, raw_row_sha256, line_number);
CREATE INDEX source_rows_file_source_target_idx
    ON source_rows (
        file_id, source_text_sha256, source_text_utf8,
        target_text_utf8, line_number
    ) WHERE row_kind = 'pair';
CREATE INDEX source_rows_pair_source_idx
    ON source_rows (
        source_language, target_language, source_text_sha256,
        classification, file_id, line_number
    );
CREATE INDEX source_rows_import_class_idx
    ON source_rows (file_import_id, classification, line_number);

CREATE TRIGGER import_authorities_no_update
BEFORE UPDATE ON import_authorities
BEGIN
    SELECT RAISE(ABORT, 'import_authorities is immutable');
END;
CREATE TRIGGER import_authorities_no_delete
BEFORE DELETE ON import_authorities
BEGIN
    SELECT RAISE(ABORT, 'import_authorities is immutable');
END;
CREATE TRIGGER file_imports_no_update
BEFORE UPDATE ON file_imports
BEGIN
    SELECT RAISE(ABORT, 'file_imports is immutable');
END;
CREATE TRIGGER file_imports_no_delete
BEFORE DELETE ON file_imports
BEGIN
    SELECT RAISE(ABORT, 'file_imports is immutable');
END;
CREATE TRIGGER file_imports_custody_guard
BEFORE INSERT ON file_imports
WHEN NOT EXISTS (
    SELECT 1
    FROM dataset_files AS f
    JOIN import_runs AS r
      ON r.import_run_id = NEW.import_run_id
     AND r.dataset_id = NEW.dataset_id
    WHERE f.file_id = NEW.file_id
      AND f.dataset_id = NEW.dataset_id
      AND f.artifact_sha256 = NEW.artifact_sha256
      AND f.source_path = NEW.source_path
      AND f.artifact_id = NEW.artifact_id
      AND f.git_blob_oid = NEW.git_blob_oid
      AND f.source_revision = NEW.source_revision
      AND f.license_identifier = NEW.license_identifier
      AND f.byte_length = NEW.byte_length
      AND f.source_language = NEW.source_language
      AND (
          f.target_language = NEW.target_language OR
          (f.target_language IS NULL AND NEW.target_language IS NULL)
      )
)
BEGIN
    SELECT RAISE(ABORT, 'file import custody does not match its dataset file');
END;
CREATE TRIGGER source_rows_no_update
BEFORE UPDATE ON source_rows
BEGIN
    SELECT RAISE(ABORT, 'source_rows is immutable');
END;
CREATE TRIGGER source_rows_no_delete
BEFORE DELETE ON source_rows
BEGIN
    SELECT RAISE(ABORT, 'source_rows is immutable');
END;
CREATE TRIGGER source_rows_custody_guard
BEFORE INSERT ON source_rows
WHEN NOT EXISTS (
    SELECT 1
    FROM file_imports AS i
    WHERE i.file_import_id = NEW.file_import_id
      AND i.dataset_id = NEW.dataset_id
      AND i.file_id = NEW.file_id
      AND i.source_language = NEW.source_language
      AND (
          i.target_language = NEW.target_language OR
          (i.target_language IS NULL AND NEW.target_language IS NULL)
      )
      AND (
          (i.row_format = 'pair_tsv' AND NEW.row_kind = 'pair') OR
          (i.row_format = 'wordlist' AND NEW.row_kind = 'wordlist')
      )
)
BEGIN
    SELECT RAISE(ABORT, 'source row custody does not match its file import');
END;
"""

CORPUS_SCHEMA_V3 = r"""
CREATE UNIQUE INDEX import_authorities_run_dataset_digest_idx
    ON import_authorities (import_run_id, dataset_id, import_digest);

CREATE TABLE wikidict_qa_runs (
    qa_run_id TEXT PRIMARY KEY,
    import_run_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    source_import_digest TEXT NOT NULL,
    source_parser_version TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    prefix_registry_sha256 TEXT NOT NULL,
    physical_rows INTEGER NOT NULL CHECK (physical_rows >= 0),
    classified_namespace_zero_rows INTEGER NOT NULL
        CHECK (classified_namespace_zero_rows = 0),
    namespace_quarantined_rows INTEGER NOT NULL
        CHECK (namespace_quarantined_rows >= 0),
    known_non_main_namespace_rows INTEGER NOT NULL
        CHECK (known_non_main_namespace_rows >= 0),
    unknown_colon_prefix_rows INTEGER NOT NULL
        CHECK (unknown_colon_prefix_rows >= 0),
    unknown_namespace_rows INTEGER NOT NULL
        CHECK (unknown_namespace_rows >= 0),
    quarantined_rows INTEGER NOT NULL CHECK (quarantined_rows >= 0),
    namespace_fact_count INTEGER NOT NULL CHECK (namespace_fact_count >= 0),
    anomaly_fact_count INTEGER NOT NULL CHECK (anomaly_fact_count >= 0),
    anomaly_rows INTEGER NOT NULL CHECK (anomaly_rows >= 0),
    anomaly_occurrences INTEGER NOT NULL CHECK (anomaly_occurrences >= 0),
    reciprocal_disagreement_count INTEGER NOT NULL
        CHECK (reciprocal_disagreement_count >= 0),
    reciprocal_member_rows INTEGER NOT NULL
        CHECK (reciprocal_member_rows >= 0),
    discovery_eligible_rows INTEGER NOT NULL CHECK (discovery_eligible_rows = 0),
    gap_job_eligible_rows INTEGER NOT NULL CHECK (gap_job_eligible_rows = 0),
    card_job_eligible_rows INTEGER NOT NULL CHECK (card_job_eligible_rows = 0),
    facts_sha256 TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL UNIQUE,
    receipt_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status = 'verified_with_quarantine'),
    CHECK (
        namespace_quarantined_rows + unknown_namespace_rows = physical_rows
    ),
    CHECK (known_non_main_namespace_rows <= namespace_quarantined_rows),
    CHECK (unknown_colon_prefix_rows <= namespace_quarantined_rows),
    CHECK (quarantined_rows <= physical_rows),
    CHECK (anomaly_rows <= physical_rows),
    CHECK (reciprocal_member_rows <= physical_rows),
    UNIQUE (import_run_id, policy_version, prefix_registry_sha256),
    FOREIGN KEY (import_run_id, dataset_id)
        REFERENCES import_runs(import_run_id, dataset_id),
    FOREIGN KEY (import_run_id, dataset_id, source_import_digest)
        REFERENCES import_authorities(import_run_id, dataset_id, import_digest)
);

CREATE TABLE wikidict_namespace_quarantines (
    namespace_quarantine_id TEXT PRIMARY KEY,
    qa_run_id TEXT NOT NULL REFERENCES wikidict_qa_runs(qa_run_id),
    fact_ordinal INTEGER NOT NULL CHECK (fact_ordinal >= 1),
    source_row_id TEXT NOT NULL REFERENCES source_rows(source_row_id),
    file_import_id TEXT NOT NULL,
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    field_role TEXT NOT NULL CHECK (field_role IN ('source','target')),
    language TEXT NOT NULL,
    title_utf8_sha256 TEXT NOT NULL,
    exact_prefix_utf8 BLOB NOT NULL,
    reason_code TEXT NOT NULL CHECK (reason_code IN (
        'known_non_main_namespace_prefix','unknown_colon_prefix'
    )),
    namespace_family TEXT,
    repair_status TEXT NOT NULL CHECK (
        repair_status = 'retained_exact_no_prefix_stripping'
    ),
    discovery_eligible INTEGER NOT NULL CHECK (discovery_eligible = 0),
    gap_job_eligible INTEGER NOT NULL CHECK (gap_job_eligible = 0),
    card_job_eligible INTEGER NOT NULL CHECK (card_job_eligible = 0),
    CHECK (
        (reason_code = 'known_non_main_namespace_prefix' AND
            namespace_family IS NOT NULL) OR
        (reason_code = 'unknown_colon_prefix' AND
            namespace_family IS NULL)
    ),
    UNIQUE (qa_run_id, fact_ordinal),
    UNIQUE (qa_run_id, source_row_id, field_role)
);

CREATE TABLE wikidict_anomaly_facts (
    anomaly_fact_id TEXT PRIMARY KEY,
    qa_run_id TEXT NOT NULL REFERENCES wikidict_qa_runs(qa_run_id),
    fact_ordinal INTEGER NOT NULL CHECK (fact_ordinal >= 1),
    source_row_id TEXT NOT NULL REFERENCES source_rows(source_row_id),
    file_import_id TEXT NOT NULL,
    line_number INTEGER NOT NULL CHECK (line_number >= 1),
    field_role TEXT NOT NULL CHECK (field_role IN ('source','target')),
    anomaly_code TEXT NOT NULL CHECK (
        anomaly_code = 'corrupt_placeholder_u0026'
    ),
    marker_utf8 BLOB NOT NULL CHECK (marker_utf8 = X'4040407530303236'),
    occurrence_count INTEGER NOT NULL CHECK (occurrence_count >= 1),
    repair_status TEXT NOT NULL CHECK (
        repair_status = 'retained_exact_no_auto_repair'
    ),
    discovery_eligible INTEGER NOT NULL CHECK (discovery_eligible = 0),
    gap_job_eligible INTEGER NOT NULL CHECK (gap_job_eligible = 0),
    card_job_eligible INTEGER NOT NULL CHECK (card_job_eligible = 0),
    UNIQUE (qa_run_id, fact_ordinal),
    UNIQUE (qa_run_id, source_row_id, field_role, anomaly_code)
);

CREATE TABLE wikidict_reciprocal_disagreements (
    reciprocal_disagreement_id TEXT PRIMARY KEY,
    qa_run_id TEXT NOT NULL REFERENCES wikidict_qa_runs(qa_run_id),
    fact_ordinal INTEGER NOT NULL CHECK (fact_ordinal >= 1),
    forward_source_row_id TEXT NOT NULL REFERENCES source_rows(source_row_id),
    reverse_source_row_id TEXT NOT NULL REFERENCES source_rows(source_row_id),
    forward_file_import_id TEXT NOT NULL,
    forward_line_number INTEGER NOT NULL CHECK (forward_line_number >= 1),
    reverse_file_import_id TEXT NOT NULL,
    reverse_line_number INTEGER NOT NULL CHECK (reverse_line_number >= 1),
    language_a TEXT NOT NULL,
    language_b TEXT NOT NULL,
    shared_title_sha256 TEXT NOT NULL,
    forward_source_sha256 TEXT NOT NULL,
    reverse_target_sha256 TEXT NOT NULL,
    reason_code TEXT NOT NULL CHECK (
        reason_code = 'reciprocal_target_disagreement'
    ),
    repair_status TEXT NOT NULL CHECK (
        repair_status = 'retained_exact_no_auto_repair'
    ),
    discovery_eligible INTEGER NOT NULL CHECK (discovery_eligible = 0),
    gap_job_eligible INTEGER NOT NULL CHECK (gap_job_eligible = 0),
    card_job_eligible INTEGER NOT NULL CHECK (card_job_eligible = 0),
    CHECK (language_a < language_b),
    CHECK (forward_source_row_id <> reverse_source_row_id),
    CHECK (forward_source_sha256 <> reverse_target_sha256),
    UNIQUE (qa_run_id, fact_ordinal),
    UNIQUE (qa_run_id, forward_source_row_id, reverse_source_row_id)
);

CREATE INDEX wikidict_qa_runs_import_idx
    ON wikidict_qa_runs (import_run_id, qa_run_id);
CREATE INDEX wikidict_namespace_quarantines_run_reason_idx
    ON wikidict_namespace_quarantines (
        qa_run_id, reason_code, file_import_id, line_number, fact_ordinal
    );
CREATE INDEX wikidict_namespace_quarantines_source_order_idx
    ON wikidict_namespace_quarantines (
        qa_run_id, file_import_id, line_number, fact_ordinal
    );
CREATE INDEX wikidict_namespace_quarantines_run_row_idx
    ON wikidict_namespace_quarantines (
        qa_run_id, source_row_id, field_role
    );
CREATE INDEX wikidict_anomaly_facts_source_order_idx
    ON wikidict_anomaly_facts (
        qa_run_id, file_import_id, line_number, fact_ordinal
    );
CREATE INDEX wikidict_anomaly_facts_run_row_idx
    ON wikidict_anomaly_facts (qa_run_id, source_row_id, field_role);
CREATE INDEX wikidict_reciprocal_forward_idx
    ON wikidict_reciprocal_disagreements (
        qa_run_id, forward_file_import_id, forward_line_number, fact_ordinal
    );
CREATE INDEX wikidict_reciprocal_reverse_idx
    ON wikidict_reciprocal_disagreements (
        qa_run_id, reverse_source_row_id, reciprocal_disagreement_id
    );
CREATE INDEX file_imports_run_file_idx
    ON file_imports (import_run_id, file_import_id);
CREATE INDEX source_rows_namespace_candidate_idx
    ON source_rows (file_import_id, line_number)
    WHERE instr(source_text_utf8, X'3A') > 0 OR
          (target_text_utf8 IS NOT NULL AND instr(target_text_utf8, X'3A') > 0);
CREATE INDEX source_rows_anomaly_candidate_idx
    ON source_rows (file_import_id, line_number)
    WHERE anomaly_status = 'corrupt_placeholder_u0026';

CREATE TRIGGER wikidict_qa_runs_no_update
BEFORE UPDATE ON wikidict_qa_runs
BEGIN
    SELECT RAISE(ABORT, 'wikidict_qa_runs is immutable');
END;
CREATE TRIGGER wikidict_qa_runs_no_delete
BEFORE DELETE ON wikidict_qa_runs
BEGIN
    SELECT RAISE(ABORT, 'wikidict_qa_runs is immutable');
END;
CREATE TRIGGER wikidict_qa_runs_no_replace
BEFORE INSERT ON wikidict_qa_runs
WHEN EXISTS (
    SELECT 1 FROM wikidict_qa_runs AS existing
    WHERE existing.qa_run_id=NEW.qa_run_id
       OR existing.receipt_sha256=NEW.receipt_sha256
       OR (
           existing.import_run_id=NEW.import_run_id AND
           existing.policy_version=NEW.policy_version AND
           existing.prefix_registry_sha256=NEW.prefix_registry_sha256
       )
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict_qa_runs replace conflict');
END;
CREATE TRIGGER wikidict_namespace_quarantines_no_update
BEFORE UPDATE ON wikidict_namespace_quarantines
BEGIN
    SELECT RAISE(ABORT, 'wikidict_namespace_quarantines is immutable');
END;
CREATE TRIGGER wikidict_namespace_quarantines_no_delete
BEFORE DELETE ON wikidict_namespace_quarantines
BEGIN
    SELECT RAISE(ABORT, 'wikidict_namespace_quarantines is immutable');
END;
CREATE TRIGGER wikidict_namespace_quarantines_no_replace
BEFORE INSERT ON wikidict_namespace_quarantines
WHEN EXISTS (
    SELECT 1 FROM wikidict_namespace_quarantines AS existing
    WHERE existing.namespace_quarantine_id=NEW.namespace_quarantine_id
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.fact_ordinal=NEW.fact_ordinal
       )
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.source_row_id=NEW.source_row_id AND
           existing.field_role=NEW.field_role
       )
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict_namespace_quarantines replace conflict');
END;
CREATE TRIGGER wikidict_namespace_quarantines_count_guard
BEFORE INSERT ON wikidict_namespace_quarantines
WHEN NEW.fact_ordinal > (
    SELECT namespace_fact_count FROM wikidict_qa_runs
    WHERE qa_run_id = NEW.qa_run_id
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict namespace facts exceed terminal receipt');
END;
CREATE TRIGGER wikidict_namespace_quarantines_custody_guard
BEFORE INSERT ON wikidict_namespace_quarantines
WHEN NOT EXISTS (
    SELECT 1
    FROM wikidict_qa_runs AS q
    JOIN file_imports AS f ON f.import_run_id=q.import_run_id
    JOIN source_rows AS s ON s.file_import_id=f.file_import_id
    WHERE q.qa_run_id=NEW.qa_run_id
      AND s.source_row_id=NEW.source_row_id
      AND s.file_import_id=NEW.file_import_id
      AND s.line_number=NEW.line_number
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict namespace fact is outside its QA import');
END;
CREATE TRIGGER wikidict_anomaly_facts_no_update
BEFORE UPDATE ON wikidict_anomaly_facts
BEGIN
    SELECT RAISE(ABORT, 'wikidict_anomaly_facts is immutable');
END;
CREATE TRIGGER wikidict_anomaly_facts_no_delete
BEFORE DELETE ON wikidict_anomaly_facts
BEGIN
    SELECT RAISE(ABORT, 'wikidict_anomaly_facts is immutable');
END;
CREATE TRIGGER wikidict_anomaly_facts_no_replace
BEFORE INSERT ON wikidict_anomaly_facts
WHEN EXISTS (
    SELECT 1 FROM wikidict_anomaly_facts AS existing
    WHERE existing.anomaly_fact_id=NEW.anomaly_fact_id
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.fact_ordinal=NEW.fact_ordinal
       )
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.source_row_id=NEW.source_row_id AND
           existing.field_role=NEW.field_role AND
           existing.anomaly_code=NEW.anomaly_code
       )
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict_anomaly_facts replace conflict');
END;
CREATE TRIGGER wikidict_anomaly_facts_count_guard
BEFORE INSERT ON wikidict_anomaly_facts
WHEN NEW.fact_ordinal > (
    SELECT anomaly_fact_count FROM wikidict_qa_runs
    WHERE qa_run_id = NEW.qa_run_id
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict anomaly facts exceed terminal receipt');
END;
CREATE TRIGGER wikidict_anomaly_facts_custody_guard
BEFORE INSERT ON wikidict_anomaly_facts
WHEN NOT EXISTS (
    SELECT 1
    FROM wikidict_qa_runs AS q
    JOIN file_imports AS f ON f.import_run_id=q.import_run_id
    JOIN source_rows AS s ON s.file_import_id=f.file_import_id
    WHERE q.qa_run_id=NEW.qa_run_id
      AND s.source_row_id=NEW.source_row_id
      AND s.file_import_id=NEW.file_import_id
      AND s.line_number=NEW.line_number
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict anomaly fact is outside its QA import');
END;
CREATE TRIGGER wikidict_reciprocal_disagreements_no_update
BEFORE UPDATE ON wikidict_reciprocal_disagreements
BEGIN
    SELECT RAISE(ABORT, 'wikidict_reciprocal_disagreements is immutable');
END;
CREATE TRIGGER wikidict_reciprocal_disagreements_no_delete
BEFORE DELETE ON wikidict_reciprocal_disagreements
BEGIN
    SELECT RAISE(ABORT, 'wikidict_reciprocal_disagreements is immutable');
END;
CREATE TRIGGER wikidict_reciprocal_disagreements_no_replace
BEFORE INSERT ON wikidict_reciprocal_disagreements
WHEN EXISTS (
    SELECT 1 FROM wikidict_reciprocal_disagreements AS existing
    WHERE existing.reciprocal_disagreement_id=NEW.reciprocal_disagreement_id
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.fact_ordinal=NEW.fact_ordinal
       )
       OR (
           existing.qa_run_id=NEW.qa_run_id AND
           existing.forward_source_row_id=NEW.forward_source_row_id AND
           existing.reverse_source_row_id=NEW.reverse_source_row_id
       )
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict_reciprocal_disagreements replace conflict');
END;
CREATE TRIGGER wikidict_reciprocal_disagreements_count_guard
BEFORE INSERT ON wikidict_reciprocal_disagreements
WHEN NEW.fact_ordinal > (
    SELECT reciprocal_disagreement_count FROM wikidict_qa_runs
    WHERE qa_run_id = NEW.qa_run_id
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict reciprocal facts exceed terminal receipt');
END;
CREATE TRIGGER wikidict_reciprocal_disagreements_custody_guard
BEFORE INSERT ON wikidict_reciprocal_disagreements
WHEN NOT EXISTS (
    SELECT 1
    FROM wikidict_qa_runs AS q
    JOIN file_imports AS forward_file
      ON forward_file.import_run_id=q.import_run_id
    JOIN source_rows AS forward_row
      ON forward_row.file_import_id=forward_file.file_import_id
    JOIN file_imports AS reverse_file
      ON reverse_file.import_run_id=q.import_run_id
    JOIN source_rows AS reverse_row
      ON reverse_row.file_import_id=reverse_file.file_import_id
    WHERE q.qa_run_id=NEW.qa_run_id
      AND forward_row.source_row_id=NEW.forward_source_row_id
      AND forward_row.file_import_id=NEW.forward_file_import_id
      AND forward_row.line_number=NEW.forward_line_number
      AND reverse_row.source_row_id=NEW.reverse_source_row_id
      AND reverse_row.file_import_id=NEW.reverse_file_import_id
      AND reverse_row.line_number=NEW.reverse_line_number
)
BEGIN
    SELECT RAISE(ABORT, 'wikidict reciprocal fact is outside its QA import');
END;

CREATE VIEW wikidict_legacy_row_gate AS
SELECT
    q.qa_run_id,
    s.source_row_id,
    s.file_import_id,
    s.dataset_id,
    s.file_id,
    s.line_number,
    s.source_language,
    s.target_language,
    1 AS physical_row,
    NULL AS numeric_namespace,
    CASE
        WHEN EXISTS (
            SELECT 1 FROM wikidict_namespace_quarantines AS known
            WHERE known.qa_run_id = q.qa_run_id
              AND known.source_row_id = s.source_row_id
              AND known.reason_code = 'known_non_main_namespace_prefix'
        ) THEN 'quarantined_known_non_main_namespace'
        WHEN EXISTS (
            SELECT 1 FROM wikidict_namespace_quarantines AS unknown
            WHERE unknown.qa_run_id = q.qa_run_id
              AND unknown.source_row_id = s.source_row_id
              AND unknown.reason_code = 'unknown_colon_prefix'
        ) THEN 'quarantined_unknown_colon_prefix'
        ELSE 'unknown_namespace'
    END AS namespace_status,
    CASE
        WHEN s.semantic_eligibility <> 'namespace_review_required'
          OR EXISTS (
              SELECT 1 FROM wikidict_namespace_quarantines AS namespace_fact
              WHERE namespace_fact.qa_run_id = q.qa_run_id
                AND namespace_fact.source_row_id = s.source_row_id
          )
          OR EXISTS (
              SELECT 1 FROM wikidict_reciprocal_disagreements AS reciprocal
              WHERE reciprocal.qa_run_id = q.qa_run_id
                AND (
                    reciprocal.forward_source_row_id = s.source_row_id OR
                    reciprocal.reverse_source_row_id = s.source_row_id
                )
          ) THEN 'quarantined'
        ELSE 'ineligible_unknown_namespace'
    END AS qa_eligibility,
    0 AS discovery_eligible,
    0 AS gap_job_eligible,
    0 AS card_job_eligible
FROM wikidict_qa_runs AS q
JOIN file_imports AS f ON f.import_run_id = q.import_run_id
JOIN source_rows AS s ON s.file_import_id = f.file_import_id;

CREATE VIEW wikidict_qa_reason_facts AS
SELECT
    namespace_fact.qa_run_id AS qa_run_id,
    namespace_fact.source_row_id AS source_row_id,
    namespace_fact.namespace_quarantine_id AS fact_id,
    namespace_fact.file_import_id AS file_import_id,
    namespace_fact.line_number AS line_number,
    namespace_fact.fact_ordinal AS fact_ordinal,
    'namespace_quarantine' AS fact_kind,
    namespace_fact.field_role AS field_role,
    namespace_fact.reason_code AS reason_code,
    0 AS discovery_eligible,
    0 AS gap_job_eligible,
    0 AS card_job_eligible
FROM wikidict_namespace_quarantines AS namespace_fact
UNION ALL
SELECT
    anomaly.qa_run_id,
    anomaly.source_row_id,
    anomaly.anomaly_fact_id,
    anomaly.file_import_id,
    anomaly.line_number,
    anomaly.fact_ordinal,
    'source_anomaly',
    anomaly.field_role,
    anomaly.anomaly_code,
    0,
    0,
    0
FROM wikidict_anomaly_facts AS anomaly
UNION ALL
SELECT
    reciprocal.qa_run_id,
    reciprocal.forward_source_row_id,
    reciprocal.reciprocal_disagreement_id || ':forward',
    reciprocal.forward_file_import_id,
    reciprocal.forward_line_number,
    reciprocal.fact_ordinal,
    'reciprocal_disagreement',
    'source',
    reciprocal.reason_code,
    0,
    0,
    0
FROM wikidict_reciprocal_disagreements AS reciprocal
UNION ALL
SELECT
    reciprocal.qa_run_id,
    reciprocal.reverse_source_row_id,
    reciprocal.reciprocal_disagreement_id || ':reverse',
    reciprocal.reverse_file_import_id,
    reciprocal.reverse_line_number,
    reciprocal.fact_ordinal,
    'reciprocal_disagreement',
    'target',
    reciprocal.reason_code,
    0,
    0,
    0
FROM wikidict_reciprocal_disagreements AS reciprocal
UNION ALL
SELECT
    gate.qa_run_id,
    gate.source_row_id,
    gate.qa_run_id || ':' || gate.source_row_id || ':source-conflict',
    gate.file_import_id,
    gate.line_number,
    gate.line_number,
    'source_conflict',
    NULL,
    'within_file_source_target_conflict',
    0,
    0,
    0
FROM wikidict_legacy_row_gate AS gate
JOIN source_rows AS source_row ON source_row.source_row_id = gate.source_row_id
WHERE source_row.classification = 'quarantined_source_conflict';
"""

CORPUS_SCHEMA_V4 = r"""
ALTER TABLE opportunity_scores ADD COLUMN receipt_json TEXT;

DROP TRIGGER opportunity_scores_no_content_update;
CREATE TRIGGER opportunity_scores_no_content_update
BEFORE UPDATE OF opportunity_id,policy_version,total_basis_points,
                 uncertainty_basis_points,components_json,score_sha256,
                 receipt_json
ON opportunity_scores
BEGIN
    SELECT RAISE(ABORT, 'opportunity score evidence is immutable');
END;
"""

# The v3 explicit lookup index exactly duplicates the unique autoindex created
# by UNIQUE (qa_run_id, source_row_id, field_role).  Real page accounting found
# both copies at 1,365,716,992 bytes.  Drop only the rebuildable duplicate; the
# unique constraint, source facts, stable IDs, and query key order are unchanged.
CORPUS_SCHEMA_V5 = r"""
DROP INDEX wikidict_namespace_quarantines_run_row_idx;
"""

MIGRATIONS: Tuple[Tuple[int, str], ...] = (
    (1, CORPUS_SCHEMA_V1 + "\n" + CORPUS_TRIGGER_V1 + "\n"),
    (2, CORPUS_SCHEMA_V2 + "\n"),
    (3, CORPUS_SCHEMA_V3 + "\n"),
    (4, CORPUS_SCHEMA_V4 + "\n"),
    (5, CORPUS_SCHEMA_V5 + "\n"),
)
MIGRATION_DIGESTS = {
    version: _sha256(script.encode("utf-8")) for version, script in MIGRATIONS
}


def _open_corpus_root(state_descriptor: int, *, create: bool) -> Tuple[int, os.stat_result]:
    try:
        details = os.stat("corpus", dir_fd=state_descriptor, follow_symlinks=False)
    except FileNotFoundError:
        if not create:
            raise CorpusError("corpus root is unsafe")
        try:
            os.mkdir("corpus", 0o700, dir_fd=state_descriptor)
            os.fsync(state_descriptor)
        except FileExistsError:
            pass
        except OSError as exc:
            raise CorpusError("corpus root is unsafe") from exc
        details = os.stat("corpus", dir_fd=state_descriptor, follow_symlinks=False)
    except OSError as exc:
        raise CorpusError("corpus root is unsafe") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise CorpusError("corpus root is unsafe")
    descriptor = -1
    try:
        descriptor = os.open("corpus", _directory_open_flags(), dir_fd=state_descriptor)
        opened = os.fstat(descriptor)
        if not stat.S_ISDIR(opened.st_mode) or not _same_object(details, opened):
            raise CorpusError("corpus root is unsafe")
        os.fchmod(descriptor, 0o700)
        return descriptor, opened
    except Exception as exc:
        if descriptor >= 0:
            os.close(descriptor)
        if isinstance(exc, CorpusError):
            raise
        raise CorpusError("corpus root is unsafe") from exc


class CorpusStore:
    """Own one dedicated corpus database without touching Hapa event ledgers."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        activate_storage_optimization: bool = False,
    ) -> None:
        self.state_root = _absolute_without_final_resolution(state_root)
        if (
            isinstance(busy_timeout_ms, bool)
            or not isinstance(busy_timeout_ms, int)
            or not 1 <= busy_timeout_ms <= MAX_BUSY_TIMEOUT_MS
        ):
            raise CorpusError(
                "busy_timeout_ms must be a positive signed 32-bit integer"
            )
        self.busy_timeout_ms = busy_timeout_ms
        if not isinstance(activate_storage_optimization, bool):
            raise CorpusError("activate_storage_optimization must be a boolean")
        self.activate_storage_optimization = activate_storage_optimization
        self._deferred_operator_migration = False
        state_descriptor = -1
        corpus_descriptor = -1
        try:
            try:
                state_descriptor, state_details = _open_state_root(self.state_root, create=True)
            except StorageError as exc:
                raise CorpusError("state root is unsafe") from exc
            corpus_descriptor, corpus_details = _open_corpus_root(state_descriptor, create=True)
            try:
                self.state_root = _canonical_pinned_state_root(self.state_root, state_details)
            except StorageError as exc:
                raise CorpusError("state root is unsafe") from exc
            self._state_identity = (state_details.st_dev, state_details.st_ino)
            self._corpus_identity = (corpus_details.st_dev, corpus_details.st_ino)
        finally:
            if corpus_descriptor >= 0:
                os.close(corpus_descriptor)
            if state_descriptor >= 0:
                os.close(state_descriptor)
        self.root = self.state_root / "corpus"
        self.path = self.root / CORPUS_DATABASE_NAME
        self._database_identity = self._migrate()

    def close(self) -> None:
        """Connections are operation-scoped; provided for lifecycle parity."""

    def __enter__(self) -> "CorpusStore":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _validated_roots(self) -> Tuple[int, int]:
        state_descriptor = -1
        corpus_descriptor = -1
        try:
            try:
                state_descriptor, state_details = _open_state_root(self.state_root, create=False)
            except StorageError as exc:
                raise CorpusError("state root is unsafe") from exc
            if (state_details.st_dev, state_details.st_ino) != self._state_identity:
                raise CorpusError("state root identity changed")
            corpus_descriptor, corpus_details = _open_corpus_root(state_descriptor, create=False)
            if (corpus_details.st_dev, corpus_details.st_ino) != self._corpus_identity:
                raise CorpusError("corpus root identity changed")
            return state_descriptor, corpus_descriptor
        except Exception:
            if corpus_descriptor >= 0:
                os.close(corpus_descriptor)
            if state_descriptor >= 0:
                os.close(state_descriptor)
            raise

    @staticmethod
    def _safe_file(details: os.stat_result) -> bool:
        return (
            stat.S_ISREG(details.st_mode)
            and details.st_nlink == 1
            and (not hasattr(os, "geteuid") or details.st_uid == os.geteuid())
        )

    def _entry(self, suffix: str = "", *, required: bool = False) -> Optional[os.stat_result]:
        state_descriptor, corpus_descriptor = self._validated_roots()
        try:
            try:
                details = os.stat(
                    CORPUS_DATABASE_NAME + suffix,
                    dir_fd=corpus_descriptor,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                if required:
                    raise CorpusError("corpus database path is unsafe")
                return None
            except OSError as exc:
                raise CorpusError("corpus database path is unsafe") from exc
            if stat.S_ISLNK(details.st_mode) or not self._safe_file(details):
                raise CorpusError("corpus database path is unsafe")
            return details
        finally:
            os.close(corpus_descriptor)
            os.close(state_descriptor)

    def _validate_sidecars(self) -> None:
        for suffix in ("-journal", "-shm", "-wal"):
            self._entry(suffix)

    def _set_sidecar_mode(
        self,
        suffix: str,
        expected: os.stat_result,
        mode: int,
        *,
        verify_open: bool,
    ) -> bool:
        state_descriptor, corpus_descriptor = self._validated_roots()
        descriptor = -1
        try:
            try:
                current = os.stat(
                    CORPUS_DATABASE_NAME + suffix,
                    dir_fd=corpus_descriptor,
                    follow_symlinks=False,
                )
                if not self._safe_file(current) or not _same_object(
                    current, expected
                ):
                    raise CorpusError("corpus database sidecar is unsafe")
                if stat.S_IMODE(current.st_mode) != mode:
                    os.chmod(
                        CORPUS_DATABASE_NAME + suffix,
                        mode,
                        dir_fd=corpus_descriptor,
                        follow_symlinks=False,
                    )
                repaired = os.stat(
                    CORPUS_DATABASE_NAME + suffix,
                    dir_fd=corpus_descriptor,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                return False
            if not self._safe_file(repaired) or not _same_object(repaired, expected):
                raise CorpusError("corpus database sidecar is unsafe")
            if verify_open:
                descriptor = os.open(
                    CORPUS_DATABASE_NAME + suffix,
                    _file_open_flags(
                        os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                    ),
                    dir_fd=corpus_descriptor,
                )
                opened = os.fstat(descriptor)
                if not self._safe_file(opened) or not _same_object(opened, expected):
                    raise CorpusError("corpus database sidecar is unsafe")
                if stat.S_IMODE(opened.st_mode) != mode:
                    os.fchmod(descriptor, mode)
            return True
        except OSError as exc:
            raise CorpusError("corpus database sidecar is unsafe") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            os.close(corpus_descriptor)
            os.close(state_descriptor)

    def _restore_sidecar_modes(
        self, records: Mapping[str, Tuple[os.stat_result, int]]
    ) -> None:
        for suffix, (expected, mode) in records.items():
            try:
                current = self._entry(suffix)
                if current is not None and _same_object(current, expected):
                    self._set_sidecar_mode(
                        suffix, expected, mode, verify_open=False
                    )
            except CorpusError:
                # Never follow or mutate a sidecar that changed during refusal.
                continue

    def _chmod_sidecars(self) -> Dict[str, Tuple[os.stat_result, int]]:
        records: Dict[str, Tuple[os.stat_result, int]] = {}
        try:
            for suffix in ("-journal", "-shm", "-wal"):
                expected = self._entry(suffix)
                if expected is None:
                    continue
                records[suffix] = (expected, stat.S_IMODE(expected.st_mode))
                if not self._set_sidecar_mode(
                    suffix, expected, 0o600, verify_open=True
                ):
                    records.pop(suffix, None)
            return records
        except Exception:
            self._restore_sidecar_modes(records)
            raise

    def _ensure_file(self) -> os.stat_result:
        existing = self._entry()
        if existing is not None:
            return existing
        state_descriptor, corpus_descriptor = self._validated_roots()
        descriptor: Optional[int] = None
        try:
            try:
                descriptor = os.open(
                    CORPUS_DATABASE_NAME,
                    _file_open_flags(os.O_RDWR | os.O_CREAT | os.O_EXCL),
                    0o600,
                    dir_fd=corpus_descriptor,
                )
            except FileExistsError:
                descriptor = None
            except OSError as exc:
                raise CorpusError("corpus database path is unsafe") from exc
            if descriptor is not None:
                details = os.fstat(descriptor)
                if not self._safe_file(details):
                    raise CorpusError("corpus database path is unsafe")
                os.fchmod(descriptor, 0o600)
                os.fsync(descriptor)
            result = self._entry(required=True)
            assert result is not None
            return result
        finally:
            if descriptor is not None:
                os.close(descriptor)
            os.close(corpus_descriptor)
            os.close(state_descriptor)

    def _chmod_file(self, expected: os.stat_result, mode: int = 0o600) -> None:
        state_descriptor, corpus_descriptor = self._validated_roots()
        descriptor = -1
        try:
            if stat.S_IMODE(expected.st_mode) != mode:
                os.chmod(
                    CORPUS_DATABASE_NAME,
                    mode,
                    dir_fd=corpus_descriptor,
                    follow_symlinks=False,
                )
                repaired = os.stat(
                    CORPUS_DATABASE_NAME,
                    dir_fd=corpus_descriptor,
                    follow_symlinks=False,
                )
                if not self._safe_file(repaired) or not _same_object(
                    repaired, expected
                ):
                    raise CorpusError("corpus database path is unsafe")
            descriptor = os.open(
                CORPUS_DATABASE_NAME,
                _file_open_flags(os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)),
                dir_fd=corpus_descriptor,
            )
            opened = os.fstat(descriptor)
            if not self._safe_file(opened) or not _same_object(opened, expected):
                raise CorpusError("corpus database path is unsafe")
            if stat.S_IMODE(opened.st_mode) != mode:
                os.fchmod(descriptor, mode)
        except OSError as exc:
            raise CorpusError("corpus database path is unsafe") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            os.close(corpus_descriptor)
            os.close(state_descriptor)

    @staticmethod
    def _execute_schema(connection: sqlite3.Connection, script: str) -> None:
        pending = ""
        for line in script.splitlines():
            pending += line + "\n"
            if sqlite3.complete_statement(pending):
                statement = pending.strip()
                if statement:
                    connection.execute(statement)
                pending = ""
        if pending.strip():
            raise CorpusError("corpus migration script is incomplete")

    @staticmethod
    def _metadata(
        connection: sqlite3.Connection,
    ) -> Tuple[int, int, Tuple[Tuple[int, str, str], ...], int]:
        try:
            application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
            user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            objects = int(
                connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
            )
            table = connection.execute(
                "SELECT type FROM sqlite_master WHERE name='schema_migrations'"
            ).fetchone()
            if table is None:
                migrations: Tuple[Tuple[int, str, str], ...] = ()
            else:
                if table[0] != "table":
                    raise CorpusError("corpus migration metadata is invalid")
                columns = tuple(
                    str(row[1])
                    for row in connection.execute("PRAGMA table_info(schema_migrations)")
                )
                if columns != ("version", "migration_sha256", "schema_sha256"):
                    raise CorpusError("corpus migration metadata is invalid")
                migrations = tuple(
                    (int(row[0]), str(row[1]), str(row[2]))
                    for row in connection.execute(
                        "SELECT version,migration_sha256,schema_sha256 FROM schema_migrations ORDER BY version"
                    )
                )
            return application_id, user_version, migrations, objects
        except sqlite3.Error as exc:
            raise CorpusError("corpus migration metadata is unreadable") from exc

    @staticmethod
    def _validate_metadata(
        metadata: Tuple[int, int, Tuple[Tuple[int, str, str], ...], int],
        *,
        allow_supported_prior: bool = False,
    ) -> None:
        application_id, user_version, migrations, objects = metadata
        if application_id not in {0, CORPUS_APPLICATION_ID}:
            raise CorpusError("corpus database application_id is foreign")
        if user_version > CORPUS_SCHEMA_VERSION:
            raise CorpusError("corpus database schema is from a future version")
        if application_id == 0:
            if user_version != 0 or migrations or objects:
                raise CorpusError("unowned corpus database is not empty")
            return
        expected_versions = tuple(range(1, user_version + 1))
        if tuple(version for version, _digest, _schema in migrations) != expected_versions:
            raise CorpusError("corpus migration history is incomplete")
        for version, digest, schema_digest in migrations:
            if MIGRATION_DIGESTS.get(version) != digest:
                raise CorpusError("corpus migration digest does not match runtime")
            if DIGEST_RE.fullmatch(schema_digest) is None:
                raise CorpusError("corpus schema digest is invalid")
        if user_version < 1:
            raise CorpusError("corpus database schema version is invalid")
        if not allow_supported_prior and user_version != CORPUS_SCHEMA_VERSION:
            raise CorpusError("corpus database schema is incomplete")

    @staticmethod
    def _schema_digest(connection: sqlite3.Connection) -> str:
        objects = [
            {"type": str(row[0]), "name": str(row[1]), "sql": str(row[2])}
            for row in connection.execute(
                """
                SELECT type,name,sql FROM sqlite_master
                WHERE name NOT LIKE 'sqlite_%'
                ORDER BY type,name
                """
            )
        ]
        return _sha256(canonical_json(objects).encode("utf-8"))

    @classmethod
    def _validate_schema_digest(
        cls,
        connection: sqlite3.Connection,
        metadata: Tuple[int, int, Tuple[Tuple[int, str, str], ...], int],
    ) -> None:
        if metadata[0] == 0:
            return
        expected = metadata[2][-1][2] if metadata[2] else None
        if expected is None or cls._schema_digest(connection) != expected:
            raise CorpusError("corpus schema digest does not match migration history")

    def _enable_wal(self, connection: sqlite3.Connection) -> None:
        deadline = time.monotonic() + (self.busy_timeout_ms / 1000.0)
        while True:
            try:
                row = connection.execute("PRAGMA journal_mode = WAL").fetchone()
                if row is None or str(row[0]).lower() != "wal":
                    raise CorpusError("corpus database did not enter WAL mode")
                return
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                locked = code in {SQLITE_BUSY_CODE, SQLITE_LOCKED_CODE} or any(
                    marker in str(exc).lower() for marker in ("locked", "busy")
                )
                if not locked or time.monotonic() >= deadline:
                    raise CorpusError("corpus WAL initialization failed") from exc
                time.sleep(0.01)

    def _migrate(self) -> Tuple[int, int]:
        details = self._ensure_file()
        self._validate_sidecars()
        original_sidecar_modes = self._chmod_sidecars()
        original_mode = stat.S_IMODE(details.st_mode)
        self._chmod_file(details)
        try:
            connection = sqlite3.connect(
                str(self.path),
                timeout=self.busy_timeout_ms / 1000.0,
                isolation_level=None,
            )
        except (sqlite3.Error, OverflowError) as exc:
            self._restore_sidecar_modes(original_sidecar_modes)
            if original_mode != 0o600:
                try:
                    self._chmod_file(details, original_mode)
                except CorpusError:
                    pass
            raise CorpusError("corpus database is unreadable") from exc
        try:
            connection.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
            # Acquire the initializer lock before reading ownership metadata.
            # A pre-lock read can become stale while another process completes
            # the first migration, causing this process to replay schema v1.
            connection.execute("BEGIN IMMEDIATE")
            metadata = self._metadata(connection)
            self._validate_metadata(metadata, allow_supported_prior=True)
            self._validate_schema_digest(connection, metadata)
            if metadata[0] == 0:
                connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
                current_version = 0
                existing_owned_database = False
            else:
                current_version = metadata[1]
                existing_owned_database = True
            deferred_operator_migration = False
            for version, script in MIGRATIONS:
                if version <= current_version:
                    continue
                if version != current_version + 1:
                    raise CorpusError("corpus migration sequence is incomplete")
                if (
                    existing_owned_database
                    and version in OPERATOR_GATED_MIGRATIONS
                    and not self.activate_storage_optimization
                ):
                    deferred_operator_migration = True
                    break
                self._execute_schema(connection, script)
                connection.execute(
                    "INSERT INTO schema_migrations(version,migration_sha256,schema_sha256) VALUES (?,?,?)",
                    (version, MIGRATION_DIGESTS[version], self._schema_digest(connection)),
                )
                connection.execute("PRAGMA user_version = %d" % version)
                current_version = version
            migrated = self._metadata(connection)
            self._validate_metadata(
                migrated, allow_supported_prior=deferred_operator_migration
            )
            self._validate_schema_digest(connection, migrated)
            connection.commit()
            self._deferred_operator_migration = deferred_operator_migration
            self._enable_wal(connection)
            current = self._entry(required=True)
            assert current is not None
            if not _same_object(current, details):
                raise CorpusError("corpus database identity changed")
            self._validate_sidecars()
            self._chmod_sidecars()
            self._chmod_file(details)
            return (current.st_dev, current.st_ino)
        except CorpusError:
            connection.rollback()
            self._restore_sidecar_modes(original_sidecar_modes)
            if original_mode != 0o600:
                try:
                    self._chmod_file(details, original_mode)
                except CorpusError:
                    pass
            raise
        except Exception as exc:
            connection.rollback()
            self._restore_sidecar_modes(original_sidecar_modes)
            if original_mode != 0o600:
                try:
                    self._chmod_file(details, original_mode)
                except CorpusError:
                    pass
            raise CorpusError("corpus migration failed: %s" % exc.__class__.__name__) from exc
        finally:
            connection.close()

    def connect(self) -> sqlite3.Connection:
        details = self._entry(required=True)
        assert details is not None
        if (details.st_dev, details.st_ino) != self._database_identity:
            raise CorpusError("corpus database identity changed")
        self._validate_sidecars()
        self._chmod_sidecars()
        self._chmod_file(details)
        try:
            connection = sqlite3.connect(
                str(self.path),
                timeout=self.busy_timeout_ms / 1000.0,
                isolation_level=None,
            )
        except (sqlite3.Error, OverflowError) as exc:
            raise CorpusError("corpus database is unreadable") from exc
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = %d" % self.busy_timeout_ms)
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()
            if journal_mode is None or str(journal_mode[0]).lower() != "wal":
                raise CorpusError("corpus database WAL mode is not initialized")
            connection.execute("PRAGMA synchronous = FULL")
            current = self._entry(required=True)
            assert current is not None
            if not _same_object(current, details):
                raise CorpusError("corpus database identity changed")
            self._validate_sidecars()
            self._chmod_sidecars()
            self._chmod_file(details)
            metadata = self._metadata(connection)
            self._validate_metadata(
                metadata,
                allow_supported_prior=self._deferred_operator_migration,
            )
            self._validate_schema_digest(connection, metadata)
            return connection
        except sqlite3.Error as exc:
            connection.close()
            raise CorpusError("corpus database connection setup failed") from exc
        except Exception:
            connection.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _insert_exact(
        connection: sqlite3.Connection,
        table: str,
        primary_key: str,
        values: Mapping[str, Any],
    ) -> None:
        columns = tuple(values.keys())
        placeholders = ",".join("?" for _ in columns)
        connection.execute(
            "INSERT OR IGNORE INTO %s(%s) VALUES (%s)" % (table, ",".join(columns), placeholders),
            tuple(values[column] for column in columns),
        )
        row = connection.execute(
            "SELECT %s FROM %s WHERE %s=?" % (",".join(columns), table, primary_key),
            (values[primary_key],),
        ).fetchone()
        if row is None or any(row[index] != values[column] for index, column in enumerate(columns)):
            raise CorpusError("%s identity conflicts with existing corpus data" % table)

    def register_dataset(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {
            "snapshot_id",
            "catalog_id",
            "source_kind",
            "source_revision",
            "artifact_manifest_sha256",
            "license_identifier",
        }
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("dataset record is incomplete")
        snapshot_id = _require_text(value["snapshot_id"], "snapshot_id")
        record = {
            "dataset_id": _optional_record_id(
                value, "dataset_id", stable_id("dataset", snapshot_id)
            ),
            "snapshot_id": snapshot_id,
            "catalog_id": _require_text(value["catalog_id"], "catalog_id"),
            "source_kind": _require_text(value["source_kind"], "source_kind"),
            "source_revision": _require_text(value["source_revision"], "source_revision"),
            "artifact_manifest_sha256": _require_digest(value["artifact_manifest_sha256"], "artifact_manifest_sha256"),
            "license_identifier": _require_text(value["license_identifier"], "license_identifier"),
            "acquisition_status": _require_text(
                value.get("acquisition_status", "verified"), "acquisition_status"
            ),
            "extensions_json": _canonical_mapping(
                value.get("extensions", {}), "extensions"
            ),
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "datasets", "dataset_id", record)
        return dict(record)

    def register_file(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {
            "dataset_id",
            "artifact_sha256",
            "source_path",
            "artifact_kind",
            "source_revision",
            "byte_length",
            "license_identifier",
        }
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("dataset file record is incomplete")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        source_path = _require_text(value["source_path"], "source_path")
        artifact_digest = _require_digest(value["artifact_sha256"], "artifact_sha256")
        source_language = (
            _require_language(value.get("source_language"), "source_language")
            if value.get("source_language") is not None
            else None
        )
        target_language = (
            _require_language(value.get("target_language"), "target_language")
            if value.get("target_language") is not None
            else None
        )
        if (
            source_language is not None
            and target_language is not None
            and source_language == target_language
        ):
            raise CorpusError("source_language and target_language must differ")
        record = {
            "file_id": _optional_record_id(
                value,
                "file_id",
                stable_id("file", dataset_id, source_path, artifact_digest),
            ),
            "dataset_id": dataset_id,
            "artifact_sha256": artifact_digest,
            "source_path": source_path,
            "artifact_kind": _require_text(value["artifact_kind"], "artifact_kind"),
            "source_language": source_language,
            "target_language": target_language,
            "source_revision": _require_text(value["source_revision"], "source_revision"),
            "byte_length": _require_nonnegative_int(value["byte_length"], "byte_length"),
            "row_count": _require_nonnegative_int(value["row_count"], "row_count") if value.get("row_count") is not None else None,
            "license_identifier": _require_text(value["license_identifier"], "license_identifier"),
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "dataset_files", "file_id", record)
        return dict(record)

    def record_import_run(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {"dataset_id", "status", "imported_rows", "rejected_rows", "receipt"}
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("import run record is incomplete")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        receipt_json = _canonical_mapping(value["receipt"], "receipt")
        receipt_digest = _sha256(receipt_json.encode("utf-8"))
        record = {
            "import_run_id": _optional_record_id(
                value,
                "import_run_id",
                stable_id("import-run", dataset_id, receipt_digest),
            ),
            "dataset_id": dataset_id,
            "receipt_sha256": receipt_digest,
            "status": _require_text(value["status"], "status"),
            "imported_rows": _require_nonnegative_int(value["imported_rows"], "imported_rows"),
            "rejected_rows": _require_nonnegative_int(value["rejected_rows"], "rejected_rows"),
            "receipt_json": receipt_json,
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "import_runs", "import_run_id", record)
        return dict(record)

    def put_title(
        self,
        language: str,
        display_text: str,
        *,
        namespace: int = 0,
        connection: Optional[sqlite3.Connection] = None,
    ) -> Dict[str, Any]:
        namespace = _require_nonnegative_int(namespace, "namespace")
        identity = title_identity(language, display_text)
        title_record = {
            key: identity[key]
            for key in ("title_id", "language", "display_text", "display_utf8", "display_sha256", "nfc_text")
        }
        title_record["namespace"] = namespace

        def write(selected: sqlite3.Connection) -> None:
            self._insert_exact(selected, "titles", "title_id", title_record)
            for kind, alias in (("nfc", identity["nfc_text"]), ("search", identity["search_alias"])):
                alias_record = {
                    "alias_id": stable_id("title-alias", identity["title_id"], kind, alias),
                    "title_id": identity["title_id"],
                    "language": identity["language"],
                    "alias_kind": kind,
                    "alias_text": alias,
                    "alias_nfc": unicodedata.normalize("NFC", alias),
                    "search_text": unicodedata.normalize("NFC", alias.casefold()),
                }
                self._insert_exact(selected, "title_aliases", "alias_id", alias_record)

        if connection is not None:
            write(connection)
        else:
            with self.transaction() as selected:
                write(selected)
        result = dict(identity)
        result["namespace"] = namespace
        return result

    def put_title_observation(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {
            "dataset_id",
            "file_id",
            "line_number",
            "title_id",
            "raw_row_sha256",
            "eligibility",
            "truth_status",
        }
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("title observation is incomplete")
        line = _require_nonnegative_int(value["line_number"], "line_number")
        if line < 1:
            raise CorpusError("line_number must be positive")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        file_id = _require_text(value["file_id"], "file_id")
        title_id = _require_text(value["title_id"], "title_id")
        raw_digest = _require_digest(value["raw_row_sha256"], "raw_row_sha256")
        eligibility = _require_choice(
            value["eligibility"], "eligibility", CORPUS_ELIGIBILITY
        )
        truth_status = _require_choice(
            value["truth_status"], "truth_status", CORPUS_EDGE_TRUTH_STATES
        )
        record = {
            "observation_id": _optional_record_id(
                value,
                "observation_id",
                stable_id(
                    "title-observation",
                    dataset_id,
                    file_id,
                    line,
                    title_id,
                    raw_digest,
                ),
            ),
            "dataset_id": dataset_id,
            "file_id": file_id,
            "line_number": line,
            "title_id": title_id,
            "raw_row_sha256": raw_digest,
            "eligibility": eligibility,
            "truth_status": truth_status,
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "title_observations", "observation_id", record)
        return dict(record)

    def put_edge(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {
            "dataset_id",
            "file_id",
            "line_number",
            "source_title_id",
            "target_title_id",
            "source_language",
            "target_language",
            "evidence_kind",
            "eligibility",
            "truth_status",
            "raw_row_sha256",
        }
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("edge record is incomplete")
        line = _require_nonnegative_int(value["line_number"], "line_number")
        if line < 1:
            raise CorpusError("line_number must be positive")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        file_id = _require_text(value["file_id"], "file_id")
        source_title_id = _require_text(value["source_title_id"], "source_title_id")
        target_title_id = _require_text(value["target_title_id"], "target_title_id")
        source_language = _require_language(value["source_language"], "source_language")
        target_language = _require_language(value["target_language"], "target_language")
        if source_language == target_language:
            raise CorpusError("source_language and target_language must differ")
        evidence_kind = _require_choice(
            value["evidence_kind"], "evidence_kind", CORPUS_EVIDENCE_KINDS
        )
        eligibility = _require_choice(
            value["eligibility"], "eligibility", CORPUS_ELIGIBILITY
        )
        truth_status = _require_choice(
            value["truth_status"], "truth_status", CORPUS_EDGE_TRUTH_STATES
        )
        if evidence_kind == "interwiki_title_alignment":
            if (
                eligibility == "eligible_namespace_zero"
                and truth_status != "source_observation"
            ):
                raise CorpusError(
                    "eligible interwiki title alignment must remain a source observation"
                )
            if (
                eligibility != "eligible_namespace_zero"
                and truth_status == "source_observation"
            ):
                raise CorpusError(
                    "ineligible interwiki title alignment cannot be a source observation"
                )
        record = {
            "edge_id": _optional_record_id(
                value,
                "edge_id",
                stable_id(
                    "edge",
                    dataset_id,
                    file_id,
                    line,
                    source_title_id,
                    target_title_id,
                    evidence_kind,
                ),
            ),
            "dataset_id": dataset_id,
            "file_id": file_id,
            "line_number": line,
            "source_title_id": source_title_id,
            "target_title_id": target_title_id,
            "source_language": source_language,
            "target_language": target_language,
            "evidence_kind": evidence_kind,
            "eligibility": eligibility,
            "truth_status": truth_status,
            "raw_row_sha256": _require_digest(value["raw_row_sha256"], "raw_row_sha256"),
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "directed_edges", "edge_id", record)
        return dict(record)

    def put_reject(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {"dataset_id", "reason_code", "raw_row_sha256", "details"}
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("reject record is incomplete")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        file_id = (
            _require_text(value["file_id"], "file_id")
            if value.get("file_id") is not None
            else None
        )
        line = (
            _require_nonnegative_int(value["line_number"], "line_number")
            if value.get("line_number") is not None
            else None
        )
        if line == 0:
            raise CorpusError("line_number must be positive")
        raw_digest = _require_digest(value["raw_row_sha256"], "raw_row_sha256")
        reason = _require_text(value["reason_code"], "reason_code")
        record = {
            "reject_id": _optional_record_id(
                value,
                "reject_id",
                stable_id(
                    "reject", dataset_id, file_id or "", line or 0, reason, raw_digest
                ),
            ),
            "dataset_id": dataset_id,
            "file_id": file_id,
            "line_number": line,
            "reason_code": reason,
            "raw_row_sha256": raw_digest,
            "details_json": _canonical_mapping(value["details"], "details"),
        }
        with self.transaction() as connection:
            self._insert_exact(connection, "rejects", "reject_id", record)
        return dict(record)

    def replace_coverage(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {
            "dataset_id",
            "source_language",
            "target_language",
            "method_version",
            "eligible_rows",
            "quarantined_rows",
            "source_titles",
            "target_titles",
            "coverage_basis_points",
            "pairs",
        }
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("coverage projection is incomplete")
        dataset_id = _require_text(value["dataset_id"], "dataset_id")
        source = _require_language(value["source_language"], "source_language")
        target = _require_language(value["target_language"], "target_language")
        if source == target:
            raise CorpusError("source_language and target_language must differ")
        method = _require_text(value["method_version"], "method_version")
        if not isinstance(value["pairs"], Mapping):
            raise CorpusError("pairs must be a JSON object")
        pairs = {
            _require_text(status, "coverage status"): _require_nonnegative_int(count, "coverage row_count")
            for status, count in value["pairs"].items()
        }
        expected_id = stable_id("coverage", dataset_id, source, target, method)
        supplied_id = value.get("coverage_id")
        if supplied_id is not None and supplied_id != expected_id:
            raise CorpusError("coverage_id does not match its stable identity")
        record = {
            "coverage_id": expected_id,
            "dataset_id": dataset_id,
            "source_language": source,
            "target_language": target,
            "method_version": method,
            "eligible_rows": _require_nonnegative_int(value["eligible_rows"], "eligible_rows"),
            "quarantined_rows": _require_nonnegative_int(value["quarantined_rows"], "quarantined_rows"),
            "source_titles": _require_nonnegative_int(value["source_titles"], "source_titles"),
            "target_titles": _require_nonnegative_int(value["target_titles"], "target_titles"),
            "coverage_basis_points": _require_nonnegative_int(value["coverage_basis_points"], "coverage_basis_points"),
            "projection_sha256": "",
        }
        if record["coverage_basis_points"] > 10000:
            raise CorpusError("coverage_basis_points must not exceed 10000")
        record["projection_sha256"] = self._coverage_digest(record, pairs)
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO coverage_projections(
                    coverage_id,dataset_id,source_language,target_language,method_version,
                    eligible_rows,quarantined_rows,source_titles,target_titles,
                    coverage_basis_points,projection_sha256
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(coverage_id) DO UPDATE SET
                    eligible_rows=excluded.eligible_rows,
                    quarantined_rows=excluded.quarantined_rows,
                    source_titles=excluded.source_titles,
                    target_titles=excluded.target_titles,
                    coverage_basis_points=excluded.coverage_basis_points,
                    projection_sha256=excluded.projection_sha256
                """,
                tuple(record.values()),
            )
            connection.execute("DELETE FROM coverage_pairs WHERE coverage_id=?", (record["coverage_id"],))
            connection.executemany(
                "INSERT INTO coverage_pairs(coverage_id,status,row_count) VALUES (?,?,?)",
                ((record["coverage_id"], status, count) for status, count in sorted(pairs.items())),
            )
        result = dict(record)
        result["pairs"] = dict(sorted(pairs.items()))
        return result

    @staticmethod
    def _coverage_digest(record: Mapping[str, Any], pairs: Mapping[str, int]) -> str:
        covered = {
            key: record[key]
            for key in (
                "coverage_id",
                "dataset_id",
                "source_language",
                "target_language",
                "method_version",
                "eligible_rows",
                "quarantined_rows",
                "source_titles",
                "target_titles",
                "coverage_basis_points",
            )
        }
        covered["pairs"] = dict(sorted(pairs.items()))
        return _sha256(canonical_json(covered).encode("utf-8"))

    def put_opportunity(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        canonical_fields = (
            "opportunity_id",
            "source_language",
            "source_lexical_sense_id",
            "target_language",
            "target_realization",
            "truth_status",
            "snapshot_ids",
            "signal_ids",
            "lexical_evidence_ids",
            "usage_evidence_ids",
            "counterevidence_ids",
            "evidence_obligations",
            "review_status",
            "candidate_only",
            "accepted_for_teaching",
            "publication_status",
            "extensions",
        )
        storage_fields = (
            "method",
            "method_version",
            "evidence_sha256",
            "lineage_sha256",
        )
        if not isinstance(value, Mapping) or not all(
            field in value for field in canonical_fields + storage_fields
        ):
            raise CorpusError("opportunity record is incomplete")
        unexpected = set(value) - set(canonical_fields) - set(storage_fields) - {
            "schema_version"
        }
        if unexpected:
            raise CorpusError("opportunity record contains unsupported fields")
        canonical_input = {field: value[field] for field in canonical_fields}
        canonical_input["schema_version"] = value.get(
            "schema_version", "hapa.language.expression-opportunity.v1"
        )
        canonical = _normalize_opportunity_contract(canonical_input)
        record = {
            "opportunity_id": canonical["opportunity_id"],
            "schema_version": canonical["schema_version"],
            "source_language": canonical["source_language"],
            "target_language": canonical["target_language"],
            "source_lexical_sense_id": canonical["source_lexical_sense_id"],
            "target_realization": canonical["target_realization"],
            "snapshot_ids_json": _canonical_json_value(
                canonical["snapshot_ids"], "snapshot_ids"
            ),
            "signal_ids_json": _canonical_json_value(
                canonical["signal_ids"], "signal_ids"
            ),
            "lexical_evidence_ids_json": _canonical_json_value(
                canonical["lexical_evidence_ids"], "lexical_evidence_ids"
            ),
            "usage_evidence_ids_json": _canonical_json_value(
                canonical["usage_evidence_ids"], "usage_evidence_ids"
            ),
            "counterevidence_ids_json": _canonical_json_value(
                canonical["counterevidence_ids"], "counterevidence_ids"
            ),
            "evidence_obligations_json": _canonical_json_value(
                canonical["evidence_obligations"], "evidence_obligations"
            ),
            "method": _require_text(value["method"], "method"),
            "method_version": _require_text(value["method_version"], "method_version"),
            "truth_status": canonical["truth_status"],
            "review_status": canonical["review_status"],
            "evidence_sha256": _require_digest(value["evidence_sha256"], "evidence_sha256"),
            "lineage_sha256": _require_digest(value["lineage_sha256"], "lineage_sha256"),
            "candidate_only": 1,
            "accepted_for_teaching": 0,
            "publication_status": canonical["publication_status"],
            "extensions_json": _canonical_mapping(
                canonical["extensions"], "extensions"
            ),
        }
        with self.transaction() as connection:
            self._insert_exact(
                connection, "opportunities", "opportunity_id", record
            )
        return dict(record)

    @staticmethod
    def _score_digest(record: Mapping[str, Any]) -> str:
        evidence = {
            key: record[key]
            for key in (
                "opportunity_id",
                "policy_version",
                "total_basis_points",
                "uncertainty_basis_points",
                "components_json",
            )
        }
        return _sha256(canonical_json(evidence).encode("utf-8"))

    def put_score(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {"opportunity_id", "policy_version", "total_basis_points", "uncertainty_basis_points", "components"}
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("opportunity score is incomplete")
        components_json = _canonical_mapping(value["components"], "components")
        record: Dict[str, Any] = {
            "opportunity_id": _require_text(value["opportunity_id"], "opportunity_id"),
            "policy_version": _require_text(value["policy_version"], "policy_version"),
            "total_basis_points": _require_nonnegative_int(value["total_basis_points"], "total_basis_points"),
            "uncertainty_basis_points": _require_nonnegative_int(value["uncertainty_basis_points"], "uncertainty_basis_points"),
            "components_json": components_json,
        }
        receipt = value.get("receipt")
        if receipt is None:
            record["receipt_json"] = None
        else:
            if not isinstance(receipt, Mapping):
                raise CorpusError("opportunity score receipt must be an object")
            receipt_json = _canonical_mapping(receipt, "receipt")
            if (
                receipt.get("opportunity_id") != record["opportunity_id"]
                or receipt.get("policy_version") != record["policy_version"]
                or receipt.get("total_basis_points") != record["total_basis_points"]
                or receipt.get("uncertainty_basis_points")
                != record["uncertainty_basis_points"]
                or receipt.get("components") != value["components"]
                or receipt.get("candidate_only") is not True
                or receipt.get("accepted_for_teaching") is not False
            ):
                raise CorpusError(
                    "opportunity score receipt does not bind the stored projection"
                )
            record["receipt_json"] = receipt_json
        if record["total_basis_points"] > 10000 or record["uncertainty_basis_points"] > 10000:
            raise CorpusError("score basis points must not exceed 10000")
        record["score_sha256"] = self._score_digest(record)
        selection_explicit = (
            "is_current" in value or "expected_current_policy_version" in value
        )
        is_current = value.get("is_current", True)
        if not isinstance(is_current, bool):
            raise CorpusError("is_current must be a boolean")
        requested_current = 1 if is_current else 0
        expected_current = value.get("expected_current_policy_version")
        if expected_current is not None:
            expected_current = _require_text(
                expected_current, "expected_current_policy_version"
            )
        with self.transaction() as connection:
            current_row = connection.execute(
                """
                SELECT policy_version FROM opportunity_scores
                WHERE opportunity_id=? AND is_current=1
                """,
                (record["opportunity_id"],),
            ).fetchone()
            current_policy = str(current_row[0]) if current_row is not None else None
            existing = connection.execute(
                "SELECT %s FROM opportunity_scores WHERE opportunity_id=? AND policy_version=?"
                % ",".join(record),
                (record["opportunity_id"], record["policy_version"]),
            ).fetchone()
            if existing is None:
                inserted = dict(record)
                inserted["is_current"] = 0
                connection.execute(
                    "INSERT INTO opportunity_scores(%s) VALUES (%s)"
                    % (
                        ",".join(inserted),
                        ",".join("?" for _ in inserted),
                    ),
                    tuple(inserted.values()),
                )
            elif any(
                existing[index] != record[field]
                for index, field in enumerate(record)
            ):
                raise CorpusError(
                    "opportunity score identity conflicts with existing corpus data"
                )
            if existing is not None and not selection_explicit:
                # An exact evidence retry never changes a newer current-score
                # pointer.  Selection is a separate compare-and-set action.
                pass
            elif (
                existing is not None
                and requested_current
                and current_policy == record["policy_version"]
            ):
                # An exact compare-and-set replay is already converged even
                # when it carries the previous policy version it replaced.
                pass
            elif requested_current:
                if current_policy not in {None, record["policy_version"]}:
                    if expected_current != current_policy:
                        raise CorpusError(
                            "current score compare-and-set policy does not match"
                        )
                elif expected_current not in {None, current_policy}:
                    raise CorpusError(
                        "current score compare-and-set policy does not match"
                    )
                connection.execute(
                    "UPDATE opportunity_scores SET is_current=0 WHERE opportunity_id=?",
                    (record["opportunity_id"],),
                )
                connection.execute(
                    "UPDATE opportunity_scores SET is_current=1 WHERE opportunity_id=? AND policy_version=?",
                    (record["opportunity_id"], record["policy_version"]),
                )
            else:
                if current_policy == record["policy_version"]:
                    if expected_current != current_policy:
                        raise CorpusError(
                            "current score compare-and-set policy does not match"
                        )
                    connection.execute(
                        "UPDATE opportunity_scores SET is_current=0 WHERE opportunity_id=? AND policy_version=?",
                        (record["opportunity_id"], record["policy_version"]),
                    )
                elif expected_current not in {None, current_policy}:
                    raise CorpusError(
                        "current score compare-and-set policy does not match"
                    )
            actual_current = connection.execute(
                """
                SELECT is_current FROM opportunity_scores
                WHERE opportunity_id=? AND policy_version=?
                """,
                (record["opportunity_id"], record["policy_version"]),
            ).fetchone()
        result = dict(record)
        assert actual_current is not None
        result["is_current"] = int(actual_current[0])
        return result

    def put_triage_input(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        required = {"opportunity_id", "decision_event_id", "decision_version", "triage_status", "decision_sha256"}
        if not isinstance(value, Mapping) or not required.issubset(value):
            raise CorpusError("triage input is incomplete")
        record = {
            "opportunity_id": _require_text(value["opportunity_id"], "opportunity_id"),
            "decision_event_id": _require_text(value["decision_event_id"], "decision_event_id"),
            "decision_version": _require_nonnegative_int(value["decision_version"], "decision_version"),
            "triage_status": _require_text(value["triage_status"], "triage_status"),
            "decision_sha256": _require_digest(value["decision_sha256"], "decision_sha256"),
            "privacy_class": "local_private",
            "export_class": "never",
        }
        if record["decision_version"] < 1:
            raise CorpusError("decision_version must be positive")
        expected_previous = value.get("expected_previous_version")
        if expected_previous is not None:
            expected_previous = _require_nonnegative_int(
                expected_previous, "expected_previous_version"
            )
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT %s FROM opportunity_triage_inputs WHERE opportunity_id=?"
                % ",".join(record),
                (record["opportunity_id"],),
            ).fetchone()
            if existing is None:
                if record["decision_version"] != 1 or expected_previous not in {None, 0}:
                    raise CorpusError("first triage input must start at version 1")
                connection.execute(
                    "INSERT INTO opportunity_triage_inputs(%s) VALUES (%s)"
                    % (",".join(record), ",".join("?" for _ in record)),
                    tuple(record.values()),
                )
            else:
                existing_record = {
                    field: existing[index] for index, field in enumerate(record)
                }
                current_version = int(existing_record["decision_version"])
                if record == existing_record:
                    return dict(record)
                if record["decision_version"] <= current_version:
                    raise CorpusError("triage input version is stale or conflicting")
                if record["decision_version"] != current_version + 1:
                    raise CorpusError("triage input version must be contiguous")
                if expected_previous != current_version:
                    raise CorpusError("triage input compare-and-set version does not match")
                connection.execute(
                    "UPDATE opportunity_triage_inputs SET %s WHERE opportunity_id=?"
                    % ",".join("%s=?" % field for field in record if field != "opportunity_id"),
                    tuple(record[field] for field in record if field != "opportunity_id")
                    + (record["opportunity_id"],),
                )
        return dict(record)

    @staticmethod
    def _digest_rows(connection: sqlite3.Connection, tables: Sequence[str]) -> str:
        digest = hashlib.sha256(b"hapa.language.corpus.rows.v1\x00")
        for table in tables:
            columns_info = connection.execute("PRAGMA table_info(%s)" % table).fetchall()
            columns = [str(row[1]) for row in columns_info]
            primary = [str(row[1]) for row in sorted(columns_info, key=lambda row: int(row[5])) if int(row[5])]
            order = primary or columns
            digest.update((table + "\x00").encode("utf-8"))
            query = "SELECT %s FROM %s ORDER BY %s" % (
                ",".join(columns),
                table,
                ",".join(order),
            )
            for row in connection.execute(query):
                values: Dict[str, Any] = {}
                for index, column in enumerate(columns):
                    item = row[index]
                    values[column] = {"bytes_hex": bytes(item).hex()} if isinstance(item, (bytes, bytearray, memoryview)) else item
                encoded = canonical_json(values).encode("utf-8")
                digest.update(len(encoded).to_bytes(8, "big"))
                digest.update(encoded)
        return digest.hexdigest()

    def rebuild_current_projection(self) -> Dict[str, Any]:
        with self.transaction() as connection:
            source_digest = self._digest_rows(
                connection, ("opportunities", "opportunity_scores", "opportunity_triage_inputs")
            )
            rows = connection.execute(
                """
                SELECT o.opportunity_id,o.source_language,o.target_language,o.method,
                       o.truth_status,o.review_status,t.triage_status,
                       s.total_basis_points,s.uncertainty_basis_points
                FROM opportunities o
                LEFT JOIN opportunity_scores s
                  ON s.opportunity_id=o.opportunity_id AND s.is_current=1
                LEFT JOIN opportunity_triage_inputs t ON t.opportunity_id=o.opportunity_id
                ORDER BY o.source_language,o.target_language,
                         s.total_basis_points IS NULL,
                         s.total_basis_points DESC,
                         s.uncertainty_basis_points ASC,
                         o.opportunity_id
                """
            )
            connection.execute("DELETE FROM opportunity_current")
            pair: Optional[Tuple[str, str]] = None
            rank = 0
            row_count = 0
            for row in rows:
                row_count += 1
                current_pair = (str(row[1]), str(row[2]))
                if current_pair != pair:
                    pair = current_pair
                    rank = 0
                rank += 1
                connection.execute(
                    """
                    INSERT INTO opportunity_current(
                        opportunity_id,source_language,target_language,method,
                        truth_status,review_status,triage_status,score_basis_points,
                        uncertainty_basis_points,rank_position
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        row[0], row[1], row[2], row[3], row[4], row[5],
                        row[6] if row[6] is not None else "seeded",
                        row[7], row[8], rank,
                    ),
                )
            projection_digest = self._digest_rows(connection, ("opportunity_current",))
            connection.execute(
                """
                INSERT INTO projection_metadata(
                    projection_name,algorithm_version,source_sha256,projection_sha256,row_count
                ) VALUES ('opportunity_current','hapa.language.opportunity-current.v1',?,?,?)
                ON CONFLICT(projection_name) DO UPDATE SET
                    algorithm_version=excluded.algorithm_version,
                    source_sha256=excluded.source_sha256,
                    projection_sha256=excluded.projection_sha256,
                    row_count=excluded.row_count
                """,
                (source_digest, projection_digest, row_count),
            )
            return {
                "schema_version": "hapa.language.corpus-projection-rebuild.v1",
                "projection": "opportunity_current",
                "algorithm_version": "hapa.language.opportunity-current.v1",
                "source_sha256": source_digest,
                "projection_sha256": projection_digest,
                "row_count": row_count,
            }

    def projection_digest(self) -> str:
        connection = self.connect()
        try:
            return self._digest_rows(connection, ("opportunity_current",))
        finally:
            connection.close()

    def corpus_digest(self) -> str:
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            return self._digest_rows(
                connection,
                (
                    "datasets", "dataset_files", "import_runs", "import_authorities",
                    "file_imports", "source_rows", "titles", "title_aliases",
                    "title_observations", "directed_edges", "rejects", "coverage_projections",
                    "coverage_pairs", "opportunities", "opportunity_scores",
                    "opportunity_triage_inputs", "opportunity_current", "projection_metadata",
                    "wikidict_qa_runs", "wikidict_namespace_quarantines",
                    "wikidict_anomaly_facts", "wikidict_reciprocal_disagreements",
                ),
            )
        finally:
            connection.rollback()
            connection.close()

    def search_titles(
        self, language: str, prefix: str, *, limit: int = DEFAULT_QUERY_LIMIT
    ) -> List[Dict[str, Any]]:
        language = _require_language(language)
        prefix = _require_text(prefix, "prefix")
        limit = _bounded_limit(limit)
        search = unicodedata.normalize("NFC", prefix.casefold())
        connection = self.connect()
        try:
            rows = connection.execute(
                """
                SELECT t.title_id,t.language,t.display_text,t.display_sha256,t.nfc_text,t.namespace
                FROM title_aliases a
                JOIN titles t ON t.title_id=a.title_id
                WHERE a.language=? AND a.alias_kind='search'
                  AND a.search_text>=? AND a.search_text<?
                ORDER BY a.search_text,a.title_id LIMIT ?
                """,
                (language, search, search + "\U0010ffff", limit),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def query_source_rows(
        self,
        file_id: str,
        *,
        after_line: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return bounded exact rows plus explicitly derived display/search forms."""

        file_id = _require_text(file_id, "file_id")
        after_line = _require_nonnegative_int(after_line, "after_line")
        limit = _bounded_limit(limit)
        connection = self.connect()
        try:
            rows = connection.execute(
                """
                SELECT source_row_id,file_import_id,file_id,line_number,
                       byte_offset,raw_row_bytes,raw_row_sha256,line_terminated,
                       row_kind,source_language,target_language,
                       source_text_utf8,target_text_utf8,classification,
                       duplicate_of_line_number,conflict_group_sha256,
                       anomaly_status,semantic_eligibility,
                       namespace_status,semantic_status
                FROM source_rows INDEXED BY source_rows_file_line_idx
                WHERE file_id=? AND line_number>?
                ORDER BY line_number LIMIT ?
                """,
                (file_id, after_line, limit),
            ).fetchall()
            results: List[Dict[str, Any]] = []
            for row in rows:
                exact_source = bytes(row[11])
                source_text = exact_source.decode("utf-8", "strict")
                source_nfc = unicodedata.normalize("NFC", source_text)
                target_forms: Optional[Dict[str, Any]] = None
                if row[12] is not None:
                    exact_target = bytes(row[12])
                    target_text = exact_target.decode("utf-8", "strict")
                    target_nfc = unicodedata.normalize("NFC", target_text)
                    target_forms = {
                        "exact_utf8": exact_target,
                        "exact_text": target_text,
                        "nfc_text": target_nfc,
                        "search_text": unicodedata.normalize(
                            "NFC", target_nfc.casefold()
                        ),
                    }
                results.append(
                    {
                        "source_row_id": row[0],
                        "file_import_id": row[1],
                        "file_id": row[2],
                        "line_number": row[3],
                        "byte_offset": row[4],
                        "raw_row_bytes": bytes(row[5]),
                        "raw_row_sha256": row[6],
                        "line_terminated": bool(row[7]),
                        "row_kind": row[8],
                        "source_language": row[9],
                        "target_language": row[10],
                        "source_forms": {
                            "exact_utf8": exact_source,
                            "exact_text": source_text,
                            "nfc_text": source_nfc,
                            "search_text": unicodedata.normalize(
                                "NFC", source_nfc.casefold()
                            ),
                        },
                        "target_forms": target_forms,
                        "classification": row[13],
                        "duplicate_of_line_number": row[14],
                        "conflict_group_sha256": row[15],
                        "anomaly_status": row[16],
                        "semantic_eligibility": row[17],
                        "namespace_status": row[18],
                        "semantic_status": row[19],
                    }
                )
            return results
        finally:
            connection.close()

    def query_plan_audit(self) -> Dict[str, Any]:
        connection = self.connect()
        queries = {
            "titles_language": (
                "SELECT title_id FROM titles WHERE language=? AND display_text>=? ORDER BY display_text,title_id LIMIT 10",
                ("en", "a"),
                "titles_language_display_idx",
            ),
            "alias_search": (
                "SELECT title_id FROM title_aliases WHERE language=? AND search_text>=? ORDER BY search_text,title_id LIMIT 10",
                ("en", "a"),
                "title_aliases_language_alias_idx",
            ),
            "edge_pair": (
                "SELECT edge_id FROM directed_edges WHERE source_language=? AND target_language=? AND source_title_id=? ORDER BY edge_id LIMIT 10",
                ("en", "it", "fixture"),
                "edges_pair_source_idx",
            ),
            "edge_source": (
                "SELECT edge_id FROM directed_edges WHERE source_title_id=? AND target_language=? ORDER BY target_title_id,edge_id LIMIT 10",
                ("fixture", "it"),
                "edges_source_neighborhood_idx",
            ),
            "edge_target": (
                "SELECT edge_id FROM directed_edges WHERE target_title_id=? AND source_language=? ORDER BY source_title_id,edge_id LIMIT 10",
                ("fixture", "en"),
                "edges_target_neighborhood_idx",
            ),
            "opportunity_method": (
                "SELECT opportunity_id FROM opportunities WHERE source_language=? AND target_language=? AND method=? ORDER BY opportunity_id LIMIT 10",
                ("en", "it", "fixture"),
                "opportunities_pair_method_idx",
            ),
            "source_import_class": (
                "SELECT source_row_id FROM source_rows WHERE file_import_id=? AND classification=? ORDER BY line_number LIMIT 10",
                ("fixture", "source_observation"),
                "source_rows_import_class_idx",
            ),
            "source_raw_duplicate": (
                "SELECT source_row_id FROM source_rows WHERE file_id=? AND raw_row_sha256=? AND line_number<? ORDER BY line_number LIMIT 1",
                ("fixture", "0" * 64, 10),
                "source_rows_file_raw_idx",
            ),
            "source_pair_audit": (
                "SELECT source_row_id FROM source_rows WHERE row_kind='pair' AND file_id=? ORDER BY file_id,source_text_sha256,source_text_utf8,target_text_utf8,line_number LIMIT 10",
                ("fixture",),
                "source_rows_file_source_target_idx",
            ),
            "source_reciprocal_join": (
                "SELECT source_row_id FROM source_rows WHERE row_kind='pair' AND source_language=? AND target_language=? AND source_text_sha256=? ORDER BY classification,file_id,line_number LIMIT 10",
                ("en", "it", "0" * 64),
                "source_rows_pair_source_idx",
            ),
            "current_pair": (
                "SELECT opportunity_id FROM opportunity_current WHERE source_language=? AND target_language=? ORDER BY score_basis_points DESC,opportunity_id LIMIT 10",
                ("en", "it"),
                "opportunity_current_pair_score_idx",
            ),
            "current_method": (
                "SELECT opportunity_id FROM opportunity_current WHERE method=? ORDER BY score_basis_points DESC,opportunity_id LIMIT 10",
                ("fixture",),
                "opportunity_current_method_score_idx",
            ),
            "current_triage": (
                "SELECT opportunity_id FROM opportunity_current WHERE triage_status=? ORDER BY score_basis_points DESC,opportunity_id LIMIT 10",
                ("seeded",),
                "opportunity_current_triage_score_idx",
            ),
        }
        try:
            results: Dict[str, Any] = {}
            for name, (query, parameters, expected) in queries.items():
                details = tuple(
                    str(row[3])
                    for row in connection.execute("EXPLAIN QUERY PLAN " + query, parameters)
                )
                results[name] = {
                    "ok": any(expected in detail for detail in details),
                    "expected_index": expected,
                    "details": list(details),
                }
            return {
                "schema_version": "hapa.language.corpus-query-plan-audit.v1",
                "ok": all(item["ok"] for item in results.values()),
                "plans": results,
                "max_query_limit": MAX_QUERY_LIMIT,
            }
        finally:
            connection.close()

    def integrity_audit(self) -> Dict[str, Any]:
        connection = self.connect()
        errors: List[str] = []
        error_count = 0

        def add_error(value: str) -> None:
            nonlocal error_count
            error_count += 1
            if len(errors) < MAX_AUDIT_ERROR_SAMPLES:
                errors.append(value)

        try:
            connection.execute("BEGIN")
            audited_schema_version: Optional[int] = None
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity != "ok":
                add_error("sqlite_integrity:" + integrity)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                add_error("foreign_key_violation")
            try:
                metadata = self._metadata(connection)
                audited_schema_version = metadata[1]
                self._validate_metadata(
                    metadata,
                    allow_supported_prior=self._deferred_operator_migration,
                )
                self._validate_schema_digest(connection, metadata)
            except CorpusError as exc:
                add_error("migration:" + str(exc))
            title_count = 0
            for row in connection.execute(
                "SELECT title_id,language,display_text,display_utf8,display_sha256,nfc_text FROM titles ORDER BY title_id"
            ):
                title_count += 1
                try:
                    identity = title_identity(str(row[1]), str(row[2]))
                except CorpusError:
                    add_error("title_invalid:" + str(row[0]))
                    continue
                if (
                    bytes(row[3]) != identity["display_utf8"]
                    or str(row[4]) != identity["display_sha256"]
                    or str(row[5]) != identity["nfc_text"]
                    or str(row[0]) != identity["title_id"]
                ):
                    add_error("title_identity_mismatch:" + str(row[0]))
            for row in connection.execute(
                "SELECT alias_id,title_id,alias_kind,alias_text,alias_nfc,search_text FROM title_aliases ORDER BY alias_id"
            ):
                alias_text = str(row[3])
                expected_nfc = unicodedata.normalize("NFC", alias_text)
                expected_search = unicodedata.normalize("NFC", alias_text.casefold())
                expected_id = stable_id(
                    "title-alias", str(row[1]), str(row[2]), alias_text
                )
                if (
                    str(row[0]) != expected_id
                    or str(row[4]) != expected_nfc
                    or str(row[5]) != expected_search
                ):
                    add_error("title_alias_identity_mismatch:" + str(row[0]))

            def feed_framed(digest: Any, value: bytes) -> None:
                digest.update(len(value).to_bytes(8, "big"))
                digest.update(value)

            dataset_file_rows = {
                (str(row["dataset_id"]), str(row["file_id"])): dict(row)
                for row in connection.execute(
                    "SELECT * FROM dataset_files ORDER BY dataset_id,file_id"
                )
            }
            file_import_rows = {
                str(row["file_import_id"]): dict(row)
                for row in connection.execute(
                    "SELECT * FROM file_imports ORDER BY file_import_id"
                )
            }
            file_receipts: Dict[str, Dict[str, Any]] = {}
            import_files: Dict[str, List[Dict[str, Any]]] = {}
            source_states: Dict[str, Dict[str, Any]] = {}
            for file_import_id, file_import in file_import_rows.items():
                dataset_file = dataset_file_rows.get(
                    (str(file_import["dataset_id"]), str(file_import["file_id"]))
                )
                raw_receipt = str(file_import["receipt_json"])
                try:
                    file_receipt = json.loads(raw_receipt)
                    canonical_receipt = canonical_json(file_receipt)
                    receipt_basis = {
                        key: value
                        for key, value in file_receipt.items()
                        if key != "receipt_sha256"
                    }
                    expected_receipt_digest = _sha256(
                        canonical_json(receipt_basis).encode("utf-8")
                    )
                    if (
                        canonical_receipt != raw_receipt
                        or file_receipt.get("receipt_sha256")
                        != expected_receipt_digest
                        or file_receipt.get("receipt_sha256")
                        != file_import["receipt_sha256"]
                        or file_receipt.get("file_import_id") != file_import_id
                        or file_receipt.get("file_id") != file_import["file_id"]
                        or file_receipt.get("artifact_sha256")
                        != file_import["artifact_sha256"]
                        or file_receipt.get("source_path")
                        != file_import["source_path"]
                        or file_receipt.get("artifact_id")
                        != file_import["artifact_id"]
                        or file_receipt.get("git_blob_oid")
                        != file_import["git_blob_oid"]
                        or file_receipt.get("source_revision")
                        != file_import["source_revision"]
                        or file_receipt.get("license_identifier")
                        != file_import["license_identifier"]
                        or file_receipt.get("semantic_status")
                        != file_import["semantic_status"]
                        or file_receipt.get("namespace_status")
                        != file_import["namespace_status"]
                        or file_receipt.get("byte_length")
                        != file_import["byte_length"]
                        or file_receipt.get("row_format")
                        != file_import["row_format"]
                        or file_receipt.get("source_language")
                        != file_import["source_language"]
                        or file_receipt.get("target_language")
                        != file_import["target_language"]
                        or dataset_file is None
                        or file_import["artifact_sha256"]
                        != dataset_file["artifact_sha256"]
                        or file_import["source_path"] != dataset_file["source_path"]
                        or file_import["artifact_id"] != dataset_file["artifact_id"]
                        or file_import["git_blob_oid"] != dataset_file["git_blob_oid"]
                        or file_import["source_revision"]
                        != dataset_file["source_revision"]
                        or file_import["license_identifier"]
                        != dataset_file["license_identifier"]
                        or file_import["byte_length"] != dataset_file["byte_length"]
                        or file_import["source_language"]
                        != dataset_file["source_language"]
                        or file_import["target_language"]
                        != dataset_file["target_language"]
                    ):
                        raise ValueError("file receipt mismatch")
                except (TypeError, ValueError, json.JSONDecodeError):
                    add_error("file_import_receipt_mismatch:" + file_import_id)
                    file_receipt = {}
                file_receipts[file_import_id] = file_receipt
                import_files.setdefault(
                    str(file_import["import_run_id"]), []
                ).append(file_receipt)
                row_stream = hashlib.sha256()
                feed_framed(
                    row_stream, b"hapa.language.wikidict.raw-row-stream.v1"
                )
                classification = hashlib.sha256()
                feed_framed(
                    classification,
                    b"hapa.language.wikidict.row-classification.v1",
                )
                source_states[file_import_id] = {
                    "file_digest": hashlib.sha256(),
                    "git_blob_digest": hashlib.sha1(
                        ("blob %d\0" % int(file_import["byte_length"])).encode(
                            "ascii"
                        )
                    ),
                    "row_stream": row_stream,
                    "classification": classification,
                    "next_line": 1,
                    "next_offset": 0,
                    "rows": 0,
                    "observations": 0,
                    "duplicates": 0,
                    "conflicts": 0,
                    "anomalies": 0,
                    "quarantine": 0,
                    "unterminated": False,
                }

            for row in connection.execute(
                """
                SELECT source_row_id,file_import_id,file_id,line_number,
                       byte_offset,raw_row_bytes,raw_row_sha256,line_terminated,
                       row_kind,source_language,target_language,
                       source_text_utf8,source_text_sha256,
                       target_text_utf8,target_text_sha256,classification,
                       duplicate_of_line_number,conflict_group_sha256,
                       anomaly_status,semantic_eligibility,
                       namespace_status,semantic_status
                FROM source_rows ORDER BY file_import_id,line_number
                """
            ):
                file_import_id = str(row[1])
                state = source_states.get(file_import_id)
                file_import = file_import_rows.get(file_import_id)
                if state is None or file_import is None:
                    add_error("source_row_file_import_missing:" + str(row[0]))
                    continue
                raw = bytes(row[5])
                source = bytes(row[11])
                target = bytes(row[13]) if row[13] is not None else None
                line = int(row[3])
                offset = int(row[4])
                terminated = bool(row[7])
                classification_value = str(row[15])
                anomaly = str(row[18])
                semantic_eligibility = str(row[19])
                expected_raw = (
                    source + b"\t" + target
                    if str(row[8]) == "pair" and target is not None
                    else source
                )
                expected_semantic = "namespace_review_required"
                if (
                    classification_value == "quarantined_source_conflict"
                    and anomaly == "corrupt_placeholder_u0026"
                ):
                    expected_semantic = (
                        "quarantined_conflict_and_corrupt_placeholder"
                    )
                elif classification_value == "quarantined_source_conflict":
                    expected_semantic = "quarantined_source_conflict"
                elif anomaly == "corrupt_placeholder_u0026":
                    expected_semantic = "quarantined_corrupt_placeholder"
                try:
                    raw.decode("utf-8", "strict")
                    source.decode("utf-8", "strict")
                    if target is not None:
                        target.decode("utf-8", "strict")
                    valid_utf8 = True
                except UnicodeDecodeError:
                    valid_utf8 = False
                expected_row_id = stable_id(
                    "source-row",
                    file_import_id,
                    line,
                    offset,
                    _sha256(raw),
                )
                if (
                    str(row[0]) != expected_row_id
                    or str(row[2]) != file_import["file_id"]
                    or line != state["next_line"]
                    or offset != state["next_offset"]
                    or state["unterminated"]
                    or raw != expected_raw
                    or not raw
                    or b"\t" in source
                    or (target is not None and b"\t" in target)
                    or len(raw) > 1024 * 1024
                    or b"\x00" in raw
                    or b"\r" in raw
                    or (offset == 0 and raw.startswith(b"\xef\xbb\xbf"))
                    or not valid_utf8
                    or str(row[6]) != _sha256(raw)
                    or str(row[12]) != _sha256(source)
                    or (
                        (target is None and row[14] is not None)
                        or (
                            target is not None
                            and str(row[14]) != _sha256(target)
                        )
                    )
                    or str(row[9]) != file_import["source_language"]
                    or row[10] != file_import["target_language"]
                    or str(row[20]) != file_import["namespace_status"]
                    or (
                        str(row[8]) == "pair"
                        and str(row[21])
                        != file_import["semantic_status"]
                    )
                    or (
                        str(row[8]) == "wordlist"
                        and str(row[21])
                        != file_import["semantic_status"]
                    )
                    or anomaly
                    != (
                        "corrupt_placeholder_u0026"
                        if b"@@@u0026" in raw
                        else "none"
                    )
                    or semantic_eligibility != expected_semantic
                ):
                    add_error("source_row_identity_mismatch:" + str(row[0]))
                state["file_digest"].update(raw)
                state["git_blob_digest"].update(raw)
                if terminated:
                    state["file_digest"].update(b"\n")
                    state["git_blob_digest"].update(b"\n")
                feed_framed(state["row_stream"], str(line).encode("ascii"))
                feed_framed(state["row_stream"], str(offset).encode("ascii"))
                feed_framed(
                    state["row_stream"], b"1" if terminated else b"0"
                )
                feed_framed(state["row_stream"], raw)
                for value in (
                    row[6],
                    row[15],
                    row[16],
                    row[17],
                    row[18],
                    row[19],
                ):
                    feed_framed(
                        state["classification"],
                        b"" if value is None else str(value).encode("ascii"),
                    )
                state["rows"] += 1
                if classification_value == "source_observation":
                    state["observations"] += 1
                elif classification_value == "exact_duplicate":
                    state["duplicates"] += 1
                elif classification_value == "quarantined_source_conflict":
                    state["conflicts"] += 1
                if anomaly == "corrupt_placeholder_u0026":
                    state["anomalies"] += 1
                if semantic_eligibility != "namespace_review_required":
                    state["quarantine"] += 1
                state["next_line"] = line + 1
                state["next_offset"] = offset + len(raw) + (1 if terminated else 0)
                state["unterminated"] = not terminated

            for file_import_id, state in source_states.items():
                file_import = file_import_rows[file_import_id]
                receipt = file_receipts[file_import_id]
                if (
                    state["rows"] != int(file_import["row_count"])
                    or state["observations"]
                    != int(file_import["observation_rows"])
                    or state["duplicates"] != int(file_import["duplicate_rows"])
                    or state["conflicts"] != int(file_import["conflict_rows"])
                    or state["anomalies"] != int(file_import["anomaly_rows"])
                    or state["quarantine"]
                    != int(file_import["semantic_quarantine_rows"])
                    or state["next_offset"] != int(file_import["byte_length"])
                    or state["file_digest"].hexdigest()
                    != str(file_import["artifact_sha256"])
                    or state["git_blob_digest"].hexdigest()
                    != str(file_import["git_blob_oid"])
                    or state["row_stream"].hexdigest()
                    != str(file_import["row_stream_sha256"])
                    or state["classification"].hexdigest()
                    != str(file_import["classification_sha256"])
                    or receipt.get("row_count") != state["rows"]
                    or receipt.get("observation_rows") != state["observations"]
                    or receipt.get("duplicate_rows") != state["duplicates"]
                    or receipt.get("conflict_rows") != state["conflicts"]
                    or receipt.get("anomaly_rows") != state["anomalies"]
                    or receipt.get("semantic_quarantine_rows")
                    != state["quarantine"]
                    or receipt.get("row_stream_sha256")
                    != state["row_stream"].hexdigest()
                    or receipt.get("classification_sha256")
                    != state["classification"].hexdigest()
                    or str(file_import["status"])
                    != (
                        "verified_with_quarantine"
                        if state["quarantine"]
                        else "verified"
                    )
                ):
                    add_error("file_import_closure_mismatch:" + file_import_id)

            for row in connection.execute(
                """
                SELECT current.source_row_id,current.raw_row_bytes,
                       current.classification,current.conflict_group_sha256,
                       prior.raw_row_bytes,current.duplicate_of_line_number,
                       (
                           SELECT MIN(first.line_number)
                           FROM source_rows AS first
                                INDEXED BY source_rows_file_raw_idx
                           WHERE first.file_id=current.file_id
                             AND first.line_number<current.line_number
                             AND first.raw_row_sha256=current.raw_row_sha256
                             AND first.raw_row_bytes=current.raw_row_bytes
                       ) AS first_duplicate_line
                FROM source_rows AS current
                LEFT JOIN source_rows AS prior
                  ON prior.file_id=current.file_id
                 AND prior.line_number=current.duplicate_of_line_number
                WHERE current.duplicate_of_line_number IS NOT NULL
                ORDER BY current.source_row_id
                """
            ):
                if (
                    row[4] is None
                    or bytes(row[1]) != bytes(row[4])
                    or int(row[5]) != int(row[6])
                    or str(row[2])
                    not in {"exact_duplicate", "quarantined_source_conflict"}
                ):
                    add_error("source_row_duplicate_mismatch:" + str(row[0]))

            for row in connection.execute(
                """
                SELECT current.source_row_id
                FROM source_rows AS current
                WHERE current.classification='source_observation'
                  AND EXISTS (
                      SELECT 1 FROM source_rows AS prior
                           INDEXED BY source_rows_file_raw_idx
                      WHERE prior.file_id=current.file_id
                        AND prior.line_number<current.line_number
                        AND prior.raw_row_sha256=current.raw_row_sha256
                        AND prior.raw_row_bytes=current.raw_row_bytes
                  )
                ORDER BY current.source_row_id
                """
            ):
                add_error("source_row_duplicate_unclassified:" + str(row[0]))

            conflict_group: Optional[Tuple[str, str, bytes]] = None
            conflict_target_count = 0
            conflict_last_target: Optional[bytes] = None
            conflict_digest_state: Optional[Any] = None
            conflict_all_classified = True
            conflict_any_classified = False
            conflict_stored_digest: Optional[str] = None
            conflict_stored_consistent = True
            conflict_sample_id = "unknown"

            def finish_conflict_group() -> None:
                if conflict_group is None or conflict_digest_state is None:
                    return
                expected_conflict: Optional[str] = None
                if conflict_target_count > 1:
                    expected_conflict = conflict_digest_state.hexdigest()
                if (
                    (expected_conflict is None and conflict_any_classified)
                    or (
                        expected_conflict is not None
                        and (
                            not conflict_all_classified
                            or not conflict_stored_consistent
                            or conflict_stored_digest != expected_conflict
                        )
                    )
                ):
                    add_error("source_conflict_mismatch:" + conflict_sample_id)

            for row in connection.execute(
                """
                SELECT file_id,source_text_sha256,source_text_utf8,
                       target_text_utf8,source_row_id,classification,
                       conflict_group_sha256
                FROM source_rows INDEXED BY source_rows_file_source_target_idx
                WHERE row_kind='pair'
                ORDER BY file_id,source_text_sha256,source_text_utf8,
                         target_text_utf8,line_number
                """
            ):
                key = (str(row[0]), str(row[1]), bytes(row[2]))
                if conflict_group != key:
                    finish_conflict_group()
                    conflict_group = key
                    conflict_target_count = 0
                    conflict_last_target = None
                    conflict_digest_state = hashlib.sha256()
                    feed_framed(
                        conflict_digest_state,
                        b"hapa.language.wikidict.source-conflict.v1",
                    )
                    feed_framed(conflict_digest_state, key[2])
                    conflict_all_classified = True
                    conflict_any_classified = False
                    conflict_stored_digest = None
                    conflict_stored_consistent = True
                    conflict_sample_id = str(row[4])
                target_value = bytes(row[3])
                if conflict_last_target != target_value:
                    assert conflict_digest_state is not None
                    feed_framed(conflict_digest_state, target_value)
                    conflict_last_target = target_value
                    conflict_target_count += 1
                is_conflict = str(row[5]) == "quarantined_source_conflict"
                conflict_all_classified = conflict_all_classified and is_conflict
                conflict_any_classified = conflict_any_classified or is_conflict
                stored_digest = str(row[6]) if row[6] is not None else None
                if conflict_stored_digest is None:
                    conflict_stored_digest = stored_digest
                elif conflict_stored_digest != stored_digest:
                    conflict_stored_consistent = False
            finish_conflict_group()

            for authority in connection.execute(
                """
                SELECT a.*,r.receipt_sha256,r.status AS import_run_status,
                       r.imported_rows,r.rejected_rows,
                       r.receipt_json,d.snapshot_id AS dataset_snapshot_id,
                       d.artifact_manifest_sha256
                FROM import_authorities AS a
                JOIN import_runs AS r ON r.import_run_id=a.import_run_id
                JOIN datasets AS d ON d.dataset_id=a.dataset_id
                ORDER BY a.import_run_id
                """
            ):
                import_run_id = str(authority["import_run_id"])
                try:
                    import_receipt = json.loads(str(authority["receipt_json"]))
                    files = sorted(
                        import_files.get(import_run_id, []),
                        key=lambda value: value.get("source_path", ""),
                    )
                    totals = import_receipt.get("totals", {})
                    dataset_inventory: List[Dict[str, Any]] = []
                    for dataset_file in sorted(
                        (
                            value
                            for (dataset_id, _file_id), value
                            in dataset_file_rows.items()
                            if dataset_id == str(authority["dataset_id"])
                        ),
                        key=lambda value: str(value["source_path"]),
                    ):
                        artifact_kind = str(dataset_file["artifact_kind"])
                        role = (
                            "license"
                            if artifact_kind == "source_license"
                            else (
                                "readme"
                                if artifact_kind == "source_readme"
                                else "data"
                            )
                        )
                        dataset_inventory.append(
                            {
                                "file_id": dataset_file["file_id"],
                                "source_path": dataset_file["source_path"],
                                "role": role,
                                "artifact_id": dataset_file["artifact_id"],
                                "artifact_kind": dataset_file["artifact_kind"],
                                "artifact_sha256": dataset_file[
                                    "artifact_sha256"
                                ],
                                "git_blob_oid": dataset_file["git_blob_oid"],
                                "byte_length": dataset_file["byte_length"],
                                "row_count": dataset_file["row_count"],
                                "source_revision": dataset_file[
                                    "source_revision"
                                ],
                                "license_identifier": dataset_file[
                                    "license_identifier"
                                ],
                                "source_language": dataset_file[
                                    "source_language"
                                ],
                                "target_language": dataset_file[
                                    "target_language"
                                ],
                            }
                        )
                    expected_totals = {
                        "inventory_files": len(dataset_inventory),
                        "data_files": len(files),
                        "pair_files": sum(
                            row.get("row_format") == "pair_tsv" for row in files
                        ),
                        "wordlist_files": sum(
                            row.get("row_format") == "wordlist" for row in files
                        ),
                        "bytes": sum(int(row.get("byte_length", 0)) for row in files),
                        "rows": sum(int(row.get("row_count", 0)) for row in files),
                        "observation_rows": sum(
                            int(row.get("observation_rows", 0)) for row in files
                        ),
                        "duplicate_rows": sum(
                            int(row.get("duplicate_rows", 0)) for row in files
                        ),
                        "conflict_rows": sum(
                            int(row.get("conflict_rows", 0)) for row in files
                        ),
                        "anomaly_rows": sum(
                            int(row.get("anomaly_rows", 0)) for row in files
                        ),
                        "semantic_quarantine_rows": sum(
                            int(row.get("semantic_quarantine_rows", 0))
                            for row in files
                        ),
                        "titles_written": 0,
                        "directed_edges_written": 0,
                    }
                    acquisition = import_receipt.get("acquisition", {})
                    if (
                        canonical_json(import_receipt)
                        != str(authority["receipt_json"])
                        or _sha256(str(authority["receipt_json"]).encode("utf-8"))
                        != authority["receipt_sha256"]
                        or import_receipt.get("import_digest")
                        != wikidict_import_digest(import_receipt)
                        or import_receipt.get("import_digest")
                        != authority["import_digest"]
                        or import_receipt.get("import_run_id") != import_run_id
                        or import_receipt.get("dataset_id") != authority["dataset_id"]
                        or import_receipt.get("parser_version")
                        != authority["parser_version"]
                        or import_receipt.get("truth_boundary")
                        != authority["truth_boundary"]
                        or acquisition.get("job_id")
                        != authority["acquisition_job_id"]
                        or acquisition.get("receipt_sha256")
                        != authority["acquisition_receipt_sha256"]
                        or acquisition.get("snapshot_id") != authority["snapshot_id"]
                        or acquisition.get("snapshot_manifest_sha256")
                        != authority["snapshot_manifest_sha256"]
                        or acquisition.get("source_manifest_sha256")
                        != authority["source_manifest_sha256"]
                        or authority["snapshot_id"]
                        != authority["dataset_snapshot_id"]
                        or authority["snapshot_manifest_sha256"]
                        != authority["artifact_manifest_sha256"]
                        or import_receipt.get("inventory")
                        != dataset_inventory
                        or import_receipt.get("files") != files
                        or totals != expected_totals
                        or import_receipt.get("status")
                        != (
                            "verified_with_quarantine"
                            if expected_totals["semantic_quarantine_rows"]
                            else "verified"
                        )
                        or authority["import_run_status"] != "verified"
                        or int(authority["imported_rows"])
                        != expected_totals["rows"]
                        or int(authority["rejected_rows"])
                        != expected_totals["semantic_quarantine_rows"]
                    ):
                        raise ValueError("aggregate import mismatch")
                except (CorpusError, TypeError, ValueError, json.JSONDecodeError):
                    add_error("import_authority_mismatch:" + import_run_id)
            # Imported locally to avoid a module cycle: wikidict_qa owns the
            # current policy/registry requirement and exact source re-derivation.
            from .wikidict_qa import WikidictNamespaceQA

            qa_audit = WikidictNamespaceQA._audit_connection(
                connection, full=True
            )
            for qa_error in qa_audit["errors"]:
                add_error("wikidict_qa:" + str(qa_error))
            for row in connection.execute(
                """
                SELECT opportunity_id,schema_version,source_language,
                       source_lexical_sense_id,target_language,target_realization,
                       snapshot_ids_json,signal_ids_json,
                       lexical_evidence_ids_json,usage_evidence_ids_json,
                       counterevidence_ids_json,evidence_obligations_json,
                       truth_status,review_status,candidate_only,
                       accepted_for_teaching,publication_status,extensions_json,
                       method,method_version,evidence_sha256,lineage_sha256
                FROM opportunities ORDER BY opportunity_id
                """
            ):
                try:
                    opportunity_record = {
                        "opportunity_id": row[0],
                        "schema_version": row[1],
                        "source_language": row[2],
                        "source_lexical_sense_id": row[3],
                        "target_language": row[4],
                        "target_realization": row[5],
                        "snapshot_ids": json.loads(str(row[6])),
                        "signal_ids": json.loads(str(row[7])),
                        "lexical_evidence_ids": json.loads(str(row[8])),
                        "usage_evidence_ids": json.loads(str(row[9])),
                        "counterevidence_ids": json.loads(str(row[10])),
                        "evidence_obligations": json.loads(str(row[11])),
                        "truth_status": row[12],
                        "review_status": row[13],
                        "candidate_only": bool(row[14]),
                        "accepted_for_teaching": bool(row[15]),
                        "publication_status": row[16],
                        "extensions": json.loads(str(row[17])),
                    }
                    normalized_opportunity = _normalize_opportunity_contract(
                        opportunity_record
                    )
                    if (
                        normalized_opportunity["source_language"] != str(row[2])
                        or normalized_opportunity["target_language"] != str(row[4])
                    ):
                        raise CorpusError(
                            "stored opportunity languages are not canonical"
                        )
                    _require_text(row[18], "method")
                    _require_text(row[19], "method_version")
                    _require_digest(row[20], "evidence_sha256")
                    _require_digest(row[21], "lineage_sha256")
                    for index in (6, 7, 8, 9, 10, 11, 17):
                        if _canonical_json_value(
                            json.loads(str(row[index])), "stored opportunity JSON"
                        ) != str(row[index]):
                            raise CorpusError("opportunity JSON is not canonical")
                except (ContractError, CorpusError, json.JSONDecodeError, TypeError):
                    add_error("opportunity_contract_mismatch:" + str(row[0]))
            for row in connection.execute(
                """
                SELECT opportunity_id,policy_version,total_basis_points,
                       uncertainty_basis_points,components_json,score_sha256,
                       receipt_json
                FROM opportunity_scores
                ORDER BY opportunity_id,policy_version
                """
            ):
                score_record = {
                    "opportunity_id": row[0],
                    "policy_version": row[1],
                    "total_basis_points": row[2],
                    "uncertainty_basis_points": row[3],
                    "components_json": row[4],
                }
                if str(row[5]) != self._score_digest(score_record):
                    add_error(
                        "opportunity_score_identity_mismatch:%s:%s"
                        % (row[0], row[1])
                    )
                if row[6] is not None:
                    try:
                        receipt = json.loads(str(row[6]))
                        if (
                            _canonical_json_value(receipt, "stored score receipt")
                            != str(row[6])
                            or not isinstance(receipt, Mapping)
                            or receipt.get("opportunity_id") != row[0]
                            or receipt.get("policy_version") != row[1]
                            or receipt.get("total_basis_points") != row[2]
                            or receipt.get("uncertainty_basis_points") != row[3]
                            or receipt.get("components")
                            != json.loads(str(row[4]))
                            or receipt.get("candidate_only") is not True
                            or receipt.get("accepted_for_teaching") is not False
                        ):
                            raise CorpusError("stored score receipt binding mismatches")
                    except (CorpusError, json.JSONDecodeError, TypeError):
                        add_error(
                            "opportunity_score_receipt_mismatch:%s:%s"
                            % (row[0], row[1])
                        )
            for row in connection.execute(
                """
                SELECT coverage_id,dataset_id,source_language,target_language,
                       method_version,eligible_rows,quarantined_rows,source_titles,
                       target_titles,coverage_basis_points,projection_sha256
                FROM coverage_projections ORDER BY coverage_id
                """
            ):
                coverage = {
                    "coverage_id": row[0],
                    "dataset_id": row[1],
                    "source_language": row[2],
                    "target_language": row[3],
                    "method_version": row[4],
                    "eligible_rows": row[5],
                    "quarantined_rows": row[6],
                    "source_titles": row[7],
                    "target_titles": row[8],
                    "coverage_basis_points": row[9],
                }
                pairs = {
                    str(item[0]): int(item[1])
                    for item in connection.execute(
                        "SELECT status,row_count FROM coverage_pairs WHERE coverage_id=? ORDER BY status",
                        (row[0],),
                    )
                }
                expected_id = stable_id(
                    "coverage", row[1], row[2], row[3], row[4]
                )
                if (
                    row[0] != expected_id
                    or row[10] != self._coverage_digest(coverage, pairs)
                ):
                    add_error("coverage_identity_mismatch:" + str(row[0]))
            projection = connection.execute(
                """
                SELECT algorithm_version,source_sha256,projection_sha256,row_count
                FROM projection_metadata
                WHERE projection_name='opportunity_current'
                """
            ).fetchone()
            if projection is None:
                source_rows = sum(
                    int(connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])
                    for table in (
                        "opportunities",
                        "opportunity_scores",
                        "opportunity_triage_inputs",
                    )
                )
                if source_rows:
                    add_error("projection_missing")
            else:
                expected_source = self._digest_rows(
                    connection,
                    ("opportunities", "opportunity_scores", "opportunity_triage_inputs"),
                )
                actual = self._digest_rows(connection, ("opportunity_current",))
                actual_rows = int(
                    connection.execute("SELECT COUNT(*) FROM opportunity_current").fetchone()[0]
                )
                if str(projection[0]) != "hapa.language.opportunity-current.v1":
                    add_error("projection_algorithm_mismatch")
                if str(projection[1]) != expected_source:
                    add_error("projection_source_stale")
                if str(projection[2]) != actual:
                    add_error("projection_digest_mismatch")
                if int(projection[3]) != actual_rows:
                    add_error("projection_row_count_mismatch")
            counts = {
                table: int(connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])
                for table in (
                    "datasets", "dataset_files", "import_runs", "import_authorities",
                    "file_imports", "source_rows", "titles", "directed_edges",
                    "rejects", "coverage_projections", "opportunities",
                    "opportunity_current", "wikidict_qa_runs",
                    "wikidict_namespace_quarantines", "wikidict_anomaly_facts",
                    "wikidict_reciprocal_disagreements",
                )
            }
            return {
                "schema_version": "hapa.language.corpus-integrity-audit.v1",
                "ok": error_count == 0,
                "errors": errors,
                "error_count": error_count,
                "errors_truncated": error_count > len(errors),
                "max_error_samples": MAX_AUDIT_ERROR_SAMPLES,
                "counts": counts,
                "title_count_checked": title_count,
                "application_id": CORPUS_APPLICATION_ID,
                "schema_version_number": audited_schema_version,
                "latest_schema_version_number": CORPUS_SCHEMA_VERSION,
                "operator_migration_pending": (
                    None
                    if audited_schema_version is None
                    else audited_schema_version < CORPUS_SCHEMA_VERSION
                ),
            }
        finally:
            connection.rollback()
            connection.close()


class ReadOnlyCorpusStore(CorpusStore):
    """Open an explicitly selected, quiescent corpus image without mutation.

    ``CorpusStore`` is intentionally an owning writer: construction can create
    directories, migrate the schema, repair modes, and initialize WAL.  Those
    behaviors are correct for application state and wrong for a retained
    historical or restored-provider artifact.  This reader is a concrete
    ``CorpusStore`` subtype so existing read-only seal/query algorithms can be
    reused, while every connection uses SQLite's immutable read-only mode and
    no owning initializer is invoked.

    The selected image must be a single-link regular file owned by the current
    user and have no journal/WAL/SHM sidecar.  That closed, quiescent layout is
    required because immutable SQLite deliberately ignores sidecars.
    """

    external_query_source_read_only = True

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        database_path: Optional[Union[str, Path]] = None,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    ) -> None:
        if (
            isinstance(busy_timeout_ms, bool)
            or not isinstance(busy_timeout_ms, int)
            or not 1 <= busy_timeout_ms <= MAX_BUSY_TIMEOUT_MS
        ):
            raise CorpusError(
                "busy_timeout_ms must be a positive signed 32-bit integer"
            )
        requested_root = Path(
            os.path.abspath(os.fspath(Path(state_root).expanduser()))
        )
        if requested_root.is_symlink() or not requested_root.is_dir():
            raise CorpusError("read-only corpus state root is unsafe")
        root_details = requested_root.stat()
        if (
            not stat.S_ISDIR(root_details.st_mode)
            or (hasattr(os, "geteuid") and root_details.st_uid != os.geteuid())
        ):
            raise CorpusError("read-only corpus state root is unsafe")
        self.state_root = Path(os.path.realpath(str(requested_root)))
        requested_database = Path(
            os.path.abspath(
                os.fspath(
                    Path(database_path).expanduser()
                    if database_path is not None
                    else self.state_root / "corpus" / CORPUS_DATABASE_NAME
                )
            )
        )
        if requested_database.is_symlink():
            raise CorpusError("read-only corpus database path is unsafe")
        self.path = Path(os.path.realpath(str(requested_database)))
        self.root = self.path.parent
        self.busy_timeout_ms = busy_timeout_ms
        self.activate_storage_optimization = False
        self._deferred_operator_migration = True
        self._database_identity = self._read_only_details()
        self._assert_quiescent_layout()
        connection = self.connect()
        try:
            if str(connection.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                raise CorpusError("read-only corpus integrity check failed")
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise CorpusError("read-only corpus foreign keys do not verify")
        finally:
            connection.close()

    def _read_only_details(self) -> Tuple[int, int, int, int, int, int]:
        try:
            details = os.lstat(str(self.path))
        except OSError as exc:
            raise CorpusError("read-only corpus database is unavailable") from exc
        if (
            stat.S_ISLNK(details.st_mode)
            or not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        ):
            raise CorpusError(
                "read-only corpus database must be owner-held single-link regular custody"
            )
        return (
            int(details.st_dev),
            int(details.st_ino),
            int(details.st_size),
            int(getattr(details, "st_mtime_ns", int(details.st_mtime * 1e9))),
            int(getattr(details, "st_ctime_ns", int(details.st_ctime * 1e9))),
            int(stat.S_IMODE(details.st_mode)),
        )

    def _assert_quiescent_layout(self) -> None:
        for suffix in ("-journal", "-shm", "-wal"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists() or candidate.is_symlink():
                raise CorpusError(
                    "read-only corpus database must not have SQLite sidecars"
                )

    def assert_unchanged(self) -> Dict[str, Any]:
        """Return path-redacted custody after proving the selected file is unchanged."""

        self._assert_quiescent_layout()
        observed = self._read_only_details()
        if observed != self._database_identity:
            raise CorpusError("read-only corpus database identity changed")
        return {
            "filesystem_device": observed[0],
            "inode": observed[1],
            "logical_bytes": observed[2],
            "mtime_ns": observed[3],
            "ctime_ns": observed[4],
            "mode": "%04o" % observed[5],
            "single_link_regular_file": True,
            "sqlite_sidecars_absent": True,
            "path_disclosed": False,
            "read_only_immutable": True,
        }

    def connect(self) -> sqlite3.Connection:
        self.assert_unchanged()
        try:
            connection = sqlite3.connect(
                self.path.as_uri() + "?mode=ro&immutable=1",
                uri=True,
                timeout=self.busy_timeout_ms / 1000.0,
                isolation_level=None,
            )
        except (sqlite3.Error, OverflowError) as exc:
            raise CorpusError("read-only corpus database is unreadable") from exc
        connection.row_factory = sqlite3.Row
        try:
            # The full QA rederivation uses TEMP tables as bounded scratch.
            # ``mode=ro&immutable=1`` is the main-database write boundary;
            # leaving query_only disabled permits only process-local TEMP work.
            connection.execute("PRAGMA temp_store=MEMORY")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=%d" % self.busy_timeout_ms)
            metadata = self._metadata(connection)
            self._validate_metadata(metadata, allow_supported_prior=True)
            self._validate_schema_digest(connection, metadata)
            if metadata[0] != CORPUS_APPLICATION_ID:
                raise CorpusError("read-only corpus application identity is invalid")
            self.assert_unchanged()
            return connection
        except Exception:
            connection.close()
            raise


CorpusRepository = CorpusStore
