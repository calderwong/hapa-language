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
CORPUS_SCHEMA_VERSION = 1
CORPUS_DATABASE_NAME = "corpus.sqlite3"
DEFAULT_BUSY_TIMEOUT_MS = 5000
MAX_BUSY_TIMEOUT_MS = 2_147_483_647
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

MIGRATIONS: Tuple[Tuple[int, str], ...] = (
    (1, CORPUS_SCHEMA_V1 + "\n" + CORPUS_TRIGGER_V1 + "\n"),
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
        self, state_root: Union[str, Path], *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS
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
        metadata: Tuple[int, int, Tuple[Tuple[int, str, str], ...], int]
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
        if user_version != CORPUS_SCHEMA_VERSION:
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
            self._validate_metadata(metadata)
            if metadata[0] == 0:
                connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
                for version, script in MIGRATIONS:
                    self._execute_schema(connection, script)
                    connection.execute(
                        "INSERT INTO schema_migrations(version,migration_sha256,schema_sha256) VALUES (?,?,?)",
                        (version, MIGRATION_DIGESTS[version], self._schema_digest(connection)),
                    )
                connection.execute("PRAGMA user_version = %d" % CORPUS_SCHEMA_VERSION)
            migrated = self._metadata(connection)
            self._validate_metadata(migrated)
            self._validate_schema_digest(connection, migrated)
            connection.commit()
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
            self._validate_metadata(metadata)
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
                    "datasets", "dataset_files", "import_runs", "titles", "title_aliases",
                    "title_observations", "directed_edges", "rejects", "coverage_projections",
                    "coverage_pairs", "opportunities", "opportunity_scores",
                    "opportunity_triage_inputs", "opportunity_current", "projection_metadata",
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
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity != "ok":
                add_error("sqlite_integrity:" + integrity)
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                add_error("foreign_key_violation")
            try:
                metadata = self._metadata(connection)
                self._validate_metadata(metadata)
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
                       uncertainty_basis_points,components_json,score_sha256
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
                    "datasets", "dataset_files", "import_runs", "titles", "directed_edges",
                    "rejects", "coverage_projections", "opportunities", "opportunity_current",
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
                "schema_version_number": CORPUS_SCHEMA_VERSION,
            }
        finally:
            connection.rollback()
            connection.close()


CorpusRepository = CorpusStore
