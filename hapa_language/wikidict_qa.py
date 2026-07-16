"""Append-only namespace and anomaly QA for lossless WikiDict imports.

Legacy WikiDict rows do not contain numeric MediaWiki namespaces.  This module
therefore never upgrades an unprefixed title to namespace zero.  It records
exact, reason-coded quarantine facts for known non-main prefixes, unknown
ASCII-colon prefixes, corrupt placeholder markers, and reciprocal mapping
disagreements while preserving the raw row in ``source_rows``.

The modern refresh has a separate numeric-namespace gate.  Only an explicitly
supplied integer zero passes that gate; passing the namespace gate alone never
authorizes a gap or Card job.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .corpus import (
    DEFAULT_QUERY_LIMIT,
    MAX_QUERY_LIMIT,
    CorpusError,
    CorpusStore,
    stable_id,
)
from .events import canonical_json


QA_POLICY_VERSION = "hapa.language.wikidict-namespace-qa.v1"
PREFIX_REGISTRY_VERSION = "hapa.language.wikidict-non-main-prefixes.v1"
QA_RECEIPT_SCHEMA = "hapa.language.wikidict-qa-receipt.v1"
QA_REPORT_SCHEMA = "hapa.language.wikidict-qa-report.v1"
CORRUPT_PLACEHOLDER = b"@@@u0026"
ASCII_COLON = b":"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


class WikidictQAError(RuntimeError):
    """A fail-closed WikiDict QA or custody error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# This is deliberately closed, versioned, exact, and case-sensitive.  Entries
# contain no colon.  They are compared to the exact bytes before the first
# ASCII colon.  No trimming, case folding, Unicode normalization, translation,
# underscore/space substitution, or alias guessing occurs.
_PREFIX_ROWS: Tuple[Tuple[str, str, str], ...] = (
    # English Wikipedia canonical names and locally relevant aliases.
    ("en", "Talk", "talk"),
    ("en", "User", "user"),
    ("en", "User talk", "user_talk"),
    ("en", "Wikipedia", "project"),
    ("en", "Wikipedia talk", "project_talk"),
    ("en", "File", "file"),
    ("en", "File talk", "file_talk"),
    ("en", "MediaWiki", "mediawiki"),
    ("en", "MediaWiki talk", "mediawiki_talk"),
    ("en", "Template", "template"),
    ("en", "Template talk", "template_talk"),
    ("en", "Help", "help"),
    ("en", "Help talk", "help_talk"),
    ("en", "Category", "category"),
    ("en", "Category talk", "category_talk"),
    ("en", "Portal", "portal"),
    ("en", "Portal talk", "portal_talk"),
    ("en", "Draft", "draft"),
    ("en", "Draft talk", "draft_talk"),
    ("en", "TimedText", "timed_text"),
    ("en", "TimedText talk", "timed_text_talk"),
    ("en", "Module", "module"),
    ("en", "Module talk", "module_talk"),
    ("en", "Gadget", "gadget"),
    ("en", "Gadget talk", "gadget_talk"),
    ("en", "Gadget definition", "gadget_definition"),
    ("en", "Gadget definition talk", "gadget_definition_talk"),
    ("en", "Special", "special"),
    # Italian.
    ("it", "Discussione", "talk"),
    ("it", "Utente", "user"),
    ("it", "Discussioni utente", "user_talk"),
    ("it", "Wikipedia", "project"),
    ("it", "Discussioni Wikipedia", "project_talk"),
    ("it", "File", "file"),
    ("it", "Discussioni file", "file_talk"),
    ("it", "MediaWiki", "mediawiki"),
    ("it", "Discussioni MediaWiki", "mediawiki_talk"),
    ("it", "Template", "template"),
    ("it", "Discussioni template", "template_talk"),
    ("it", "Aiuto", "help"),
    ("it", "Discussioni aiuto", "help_talk"),
    ("it", "Categoria", "category"),
    ("it", "Discussioni categoria", "category_talk"),
    ("it", "Portale", "portal"),
    ("it", "Discussioni portale", "portal_talk"),
    ("it", "Progetto", "project_page"),
    ("it", "Discussioni progetto", "project_page_talk"),
    ("it", "Modulo", "module"),
    ("it", "Discussioni modulo", "module_talk"),
    ("it", "Speciale", "special"),
    # Japanese.  Exact hyphen variants are separate names, never substitutions.
    ("ja", "ノート", "talk"),
    ("ja", "利用者", "user"),
    ("ja", "利用者‐会話", "user_talk"),
    ("ja", "利用者‐ノート", "user_talk_alias"),
    ("ja", "Wikipedia", "project"),
    ("ja", "Wikipedia‐ノート", "project_talk"),
    ("ja", "ファイル", "file"),
    ("ja", "ファイル‐ノート", "file_talk"),
    ("ja", "MediaWiki", "mediawiki"),
    ("ja", "MediaWiki‐ノート", "mediawiki_talk"),
    ("ja", "Template", "template"),
    ("ja", "Template‐ノート", "template_talk"),
    ("ja", "Help", "help"),
    ("ja", "Help‐ノート", "help_talk"),
    ("ja", "カテゴリ", "category"),
    ("ja", "カテゴリ‐ノート", "category_talk"),
    ("ja", "Portal", "portal"),
    ("ja", "Portal‐ノート", "portal_talk"),
    ("ja", "プロジェクト", "project_page"),
    ("ja", "プロジェクト‐ノート", "project_page_talk"),
    ("ja", "モジュール", "module"),
    ("ja", "モジュール‐ノート", "module_talk"),
    ("ja", "特別", "special"),
    # Chinese, including exact simplified and traditional aliases.
    ("zh", "讨论", "talk"),
    ("zh", "討論", "talk_traditional"),
    ("zh", "用户", "user"),
    ("zh", "使用者", "user_traditional"),
    ("zh", "用户讨论", "user_talk"),
    ("zh", "使用者討論", "user_talk_traditional"),
    ("zh", "Wikipedia", "project"),
    ("zh", "Wikipedia讨论", "project_talk"),
    ("zh", "Wikipedia討論", "project_talk_traditional"),
    ("zh", "文件", "file"),
    ("zh", "檔案", "file_traditional"),
    ("zh", "文件讨论", "file_talk"),
    ("zh", "檔案討論", "file_talk_traditional"),
    ("zh", "MediaWiki", "mediawiki"),
    ("zh", "MediaWiki讨论", "mediawiki_talk"),
    ("zh", "MediaWiki討論", "mediawiki_talk_traditional"),
    ("zh", "模板", "template"),
    ("zh", "模板讨论", "template_talk"),
    ("zh", "模板討論", "template_talk_traditional"),
    ("zh", "帮助", "help"),
    ("zh", "說明", "help_traditional"),
    ("zh", "帮助讨论", "help_talk"),
    ("zh", "說明討論", "help_talk_traditional"),
    ("zh", "分类", "category"),
    ("zh", "分類", "category_traditional"),
    ("zh", "分类讨论", "category_talk"),
    ("zh", "分類討論", "category_talk_traditional"),
    ("zh", "Portal", "portal"),
    ("zh", "Portal讨论", "portal_talk"),
    ("zh", "Portal討論", "portal_talk_traditional"),
    ("zh", "模块", "module"),
    ("zh", "模組", "module_traditional"),
    ("zh", "模块讨论", "module_talk"),
    ("zh", "模組討論", "module_talk_traditional"),
    ("zh", "特殊", "special"),
    # Vietnamese.
    ("vi", "Thảo luận", "talk"),
    ("vi", "Thành viên", "user"),
    ("vi", "Thảo luận Thành viên", "user_talk"),
    ("vi", "Wikipedia", "project"),
    ("vi", "Thảo luận Wikipedia", "project_talk"),
    ("vi", "Tập tin", "file"),
    ("vi", "Thảo luận Tập tin", "file_talk"),
    ("vi", "MediaWiki", "mediawiki"),
    ("vi", "Thảo luận MediaWiki", "mediawiki_talk"),
    ("vi", "Bản mẫu", "template"),
    ("vi", "Thảo luận Bản mẫu", "template_talk"),
    ("vi", "Trợ giúp", "help"),
    ("vi", "Thảo luận Trợ giúp", "help_talk"),
    ("vi", "Thể loại", "category"),
    ("vi", "Thảo luận Thể loại", "category_talk"),
    ("vi", "Cổng thông tin", "portal"),
    ("vi", "Thảo luận Cổng thông tin", "portal_talk"),
    ("vi", "Mô đun", "module"),
    ("vi", "Thảo luận Mô đun", "module_talk"),
    ("vi", "Đặc biệt", "special"),
    # Korean.
    ("ko", "토론", "talk"),
    ("ko", "사용자", "user"),
    ("ko", "사용자토론", "user_talk"),
    ("ko", "위키백과", "project"),
    ("ko", "위키백과토론", "project_talk"),
    ("ko", "파일", "file"),
    ("ko", "파일토론", "file_talk"),
    ("ko", "미디어위키", "mediawiki"),
    ("ko", "미디어위키토론", "mediawiki_talk"),
    ("ko", "틀", "template"),
    ("ko", "틀토론", "template_talk"),
    ("ko", "도움말", "help"),
    ("ko", "도움말토론", "help_talk"),
    ("ko", "분류", "category"),
    ("ko", "분류토론", "category_talk"),
    ("ko", "포털", "portal"),
    ("ko", "포털토론", "portal_talk"),
    ("ko", "모듈", "module"),
    ("ko", "모듈토론", "module_talk"),
    ("ko", "특수", "special"),
)


def _build_prefix_registry() -> Mapping[str, Mapping[bytes, str]]:
    registry: Dict[str, Dict[bytes, str]] = {}
    for language, prefix, family in _PREFIX_ROWS:
        encoded = prefix.encode("utf-8")
        language_rows = registry.setdefault(language, {})
        previous = language_rows.get(encoded)
        if previous is not None and previous != family:
            raise RuntimeError("WikiDict prefix registry contains a conflict")
        language_rows[encoded] = family
    return MappingProxyType(
        {
            language: MappingProxyType(dict(values))
            for language, values in registry.items()
        }
    )


_PREFIX_REGISTRY = _build_prefix_registry()
_PREFIX_REGISTRY_CANONICAL = {
    "schema_version": PREFIX_REGISTRY_VERSION,
    "matching": {
        "delimiter": "ASCII colon U+003A",
        "case_sensitive": True,
        "normalization": "none",
        "trimming": "none",
        "translation": "none",
        "space_underscore_substitution": "none",
    },
    "entries": [
        {"language": language, "prefix": prefix, "namespace_family": family}
        for language, prefix, family in sorted(_PREFIX_ROWS)
    ],
}
PREFIX_REGISTRY_SHA256 = hashlib.sha256(
    canonical_json(_PREFIX_REGISTRY_CANONICAL).encode("utf-8")
).hexdigest()

_NAMESPACE_COLUMNS = (
    "namespace_quarantine_id",
    "qa_run_id",
    "fact_ordinal",
    "source_row_id",
    "file_import_id",
    "line_number",
    "field_role",
    "language",
    "title_utf8_sha256",
    "exact_prefix_utf8",
    "reason_code",
    "namespace_family",
    "repair_status",
    "discovery_eligible",
    "gap_job_eligible",
    "card_job_eligible",
)
_ANOMALY_COLUMNS = (
    "anomaly_fact_id",
    "qa_run_id",
    "fact_ordinal",
    "source_row_id",
    "file_import_id",
    "line_number",
    "field_role",
    "anomaly_code",
    "marker_utf8",
    "occurrence_count",
    "repair_status",
    "discovery_eligible",
    "gap_job_eligible",
    "card_job_eligible",
)
_RECIPROCAL_COLUMNS = (
    "reciprocal_disagreement_id",
    "qa_run_id",
    "fact_ordinal",
    "forward_source_row_id",
    "reverse_source_row_id",
    "forward_file_import_id",
    "forward_line_number",
    "reverse_file_import_id",
    "reverse_line_number",
    "language_a",
    "language_b",
    "shared_title_sha256",
    "forward_source_sha256",
    "reverse_target_sha256",
    "reason_code",
    "repair_status",
    "discovery_eligible",
    "gap_job_eligible",
    "card_job_eligible",
)
_FACT_TABLES = (
    ("wikidict_namespace_quarantines", _NAMESPACE_COLUMNS),
    ("wikidict_anomaly_facts", _ANOMALY_COLUMNS),
    ("wikidict_reciprocal_disagreements", _RECIPROCAL_COLUMNS),
)
_QA_TABLES = frozenset(
    {
        "wikidict_qa_runs",
        "wikidict_namespace_quarantines",
        "wikidict_anomaly_facts",
        "wikidict_reciprocal_disagreements",
    }
)
_PROTECTED_MAIN_TABLES = (
    "schema_migrations",
    "datasets",
    "dataset_files",
    "import_runs",
    "import_authorities",
    "file_imports",
    "source_rows",
    "titles",
    "title_aliases",
    "title_observations",
    "directed_edges",
    "rejects",
    "coverage_projections",
    "coverage_pairs",
    "opportunities",
    "opportunity_scores",
    "opportunity_triage_inputs",
    "opportunity_current",
    "projection_metadata",
)

_LIMITATIONS = (
    "legacy rows have no numeric namespace and remain discovery-ineligible",
    "prefix classification does not establish namespace zero",
    "title alignments are not lexical equivalence",
    "QA facts do not create titles, edges, opportunities, Cards, or ledgers",
)

_NAMESPACE_QUERY_BASE = """
SELECT fact.namespace_quarantine_id AS fact_id,
       'namespace_quarantine' AS fact_kind,fact.field_role,fact.reason_code,
       fact.discovery_eligible,fact.gap_job_eligible,fact.card_job_eligible,
       source_row.source_row_id,source_row.file_id,source_row.line_number,
       source_row.raw_row_bytes,source_row.raw_row_sha256,
       source_row.source_language,source_row.target_language,
       source_row.source_text_utf8,source_row.target_text_utf8,
       fact.file_import_id,fact.fact_ordinal
FROM wikidict_namespace_quarantines AS fact INDEXED BY {index_name}
JOIN source_rows AS source_row ON source_row.source_row_id=fact.source_row_id
WHERE fact.qa_run_id=? {reason_clause}
  AND (fact.file_import_id,fact.line_number,fact.fact_ordinal) > (?,?,?)
ORDER BY fact.file_import_id,fact.line_number,fact.fact_ordinal
LIMIT ?
"""

_ANOMALY_QUERY_SQL = """
SELECT fact.anomaly_fact_id AS fact_id,
       'source_anomaly' AS fact_kind,fact.field_role,fact.anomaly_code AS reason_code,
       fact.discovery_eligible,fact.gap_job_eligible,fact.card_job_eligible,
       source_row.source_row_id,source_row.file_id,source_row.line_number,
       source_row.raw_row_bytes,source_row.raw_row_sha256,
       source_row.source_language,source_row.target_language,
       source_row.source_text_utf8,source_row.target_text_utf8,
       fact.file_import_id,fact.fact_ordinal,fact.occurrence_count
FROM wikidict_anomaly_facts AS fact
     INDEXED BY wikidict_anomaly_facts_source_order_idx
JOIN source_rows AS source_row ON source_row.source_row_id=fact.source_row_id
WHERE fact.qa_run_id=?
  AND (fact.file_import_id,fact.line_number,fact.fact_ordinal) > (?,?,?)
ORDER BY fact.file_import_id,fact.line_number,fact.fact_ordinal
LIMIT ?
"""

_RECIPROCAL_QUERY_SQL = """
SELECT fact.reciprocal_disagreement_id AS fact_id,
       fact.reason_code,fact.discovery_eligible,fact.gap_job_eligible,
       fact.card_job_eligible,fact.fact_ordinal,
       fact.forward_file_import_id,fact.forward_line_number,
       forward_row.source_row_id AS forward_source_row_id,
       forward_row.file_id AS forward_file_id,
       forward_row.raw_row_bytes AS forward_raw_row_bytes,
       forward_row.raw_row_sha256 AS forward_raw_row_sha256,
       fact.reverse_file_import_id,fact.reverse_line_number,
       reverse_row.source_row_id AS reverse_source_row_id,
       reverse_row.file_id AS reverse_file_id,
       reverse_row.raw_row_bytes AS reverse_raw_row_bytes,
       reverse_row.raw_row_sha256 AS reverse_raw_row_sha256,
       fact.language_a,fact.language_b
FROM wikidict_reciprocal_disagreements AS fact
     INDEXED BY wikidict_reciprocal_forward_idx
JOIN source_rows AS forward_row
  ON forward_row.source_row_id=fact.forward_source_row_id
JOIN source_rows AS reverse_row
  ON reverse_row.source_row_id=fact.reverse_source_row_id
WHERE fact.qa_run_id=?
  AND (
      fact.forward_file_import_id,
      fact.forward_line_number,
      fact.fact_ordinal
  ) > (?,?,?)
ORDER BY fact.forward_file_import_id,fact.forward_line_number,fact.fact_ordinal
LIMIT ?
"""

_SOURCE_CONFLICT_QUERY_SQL = """
WITH selected_qa AS (
    SELECT qa_run_id,import_run_id
    FROM wikidict_qa_runs WHERE qa_run_id=?
)
SELECT (SELECT qa_run_id FROM selected_qa) AS qa_run_id,
       source_row.source_row_id,source_row.file_import_id,
       source_row.file_id,source_row.line_number,source_row.raw_row_bytes,
       source_row.raw_row_sha256,source_row.source_language,
       source_row.target_language,source_row.source_text_utf8,
       source_row.target_text_utf8
FROM source_rows AS source_row INDEXED BY source_rows_import_class_idx
WHERE source_row.file_import_id IN (
    SELECT file_import.file_import_id
    FROM file_imports AS file_import INDEXED BY file_imports_run_file_idx
    JOIN selected_qa AS qa ON qa.import_run_id=file_import.import_run_id
)
  AND source_row.classification='quarantined_source_conflict'
  AND (source_row.file_import_id,source_row.line_number) > (?,?)
ORDER BY source_row.file_import_id,source_row.line_number
LIMIT ?
"""

_LEGACY_GATE_QUERY_SQL = """
WITH selected_qa AS (
    SELECT qa_run_id,import_run_id
    FROM wikidict_qa_runs WHERE qa_run_id=?
)
SELECT (SELECT qa_run_id FROM selected_qa) AS qa_run_id,
       source_row.source_row_id,source_row.file_import_id,
       source_row.dataset_id,source_row.file_id,source_row.line_number,
       source_row.source_language,source_row.target_language,
       1 AS physical_row,NULL AS numeric_namespace,
       CASE
           WHEN EXISTS (
               SELECT 1
               FROM wikidict_namespace_quarantines AS known
                    INDEXED BY sqlite_autoindex_wikidict_namespace_quarantines_3
               WHERE known.qa_run_id=(SELECT qa_run_id FROM selected_qa)
                 AND known.source_row_id=source_row.source_row_id
                 AND known.reason_code='known_non_main_namespace_prefix'
           ) THEN 'quarantined_known_non_main_namespace'
           WHEN EXISTS (
               SELECT 1
               FROM wikidict_namespace_quarantines AS unknown
                    INDEXED BY sqlite_autoindex_wikidict_namespace_quarantines_3
               WHERE unknown.qa_run_id=(SELECT qa_run_id FROM selected_qa)
                 AND unknown.source_row_id=source_row.source_row_id
                 AND unknown.reason_code='unknown_colon_prefix'
           ) THEN 'quarantined_unknown_colon_prefix'
           ELSE 'unknown_namespace'
       END AS namespace_status,
       CASE
           WHEN source_row.semantic_eligibility <> 'namespace_review_required'
             OR EXISTS (
                 SELECT 1
                 FROM wikidict_namespace_quarantines AS namespace_fact
                      INDEXED BY sqlite_autoindex_wikidict_namespace_quarantines_3
                 WHERE namespace_fact.qa_run_id=(SELECT qa_run_id FROM selected_qa)
                   AND namespace_fact.source_row_id=source_row.source_row_id
             )
             OR EXISTS (
                 SELECT 1 FROM wikidict_reciprocal_disagreements AS reciprocal
                 WHERE reciprocal.qa_run_id=(SELECT qa_run_id FROM selected_qa)
                   AND reciprocal.forward_source_row_id=source_row.source_row_id
             )
             OR EXISTS (
                 SELECT 1
                 FROM wikidict_reciprocal_disagreements AS reciprocal
                      INDEXED BY wikidict_reciprocal_reverse_idx
                 WHERE reciprocal.qa_run_id=(SELECT qa_run_id FROM selected_qa)
                   AND reciprocal.reverse_source_row_id=source_row.source_row_id
             ) THEN 'quarantined'
           ELSE 'ineligible_unknown_namespace'
       END AS qa_eligibility,
       0 AS discovery_eligible,0 AS gap_job_eligible,0 AS card_job_eligible,
       source_row.raw_row_sha256
FROM source_rows AS source_row
WHERE source_row.file_import_id IN (
    SELECT file_import.file_import_id
    FROM file_imports AS file_import INDEXED BY file_imports_run_file_idx
    JOIN selected_qa AS qa ON qa.import_run_id=file_import.import_run_id
)
  AND (source_row.file_import_id,source_row.line_number) > (?,?)
ORDER BY source_row.file_import_id,source_row.line_number
LIMIT ?
"""

_UNKNOWN_NAMESPACE_QUERY_SQL = """
WITH selected_qa AS (
    SELECT qa_run_id,import_run_id
    FROM wikidict_qa_runs WHERE qa_run_id=?
)
SELECT (SELECT qa_run_id FROM selected_qa) AS qa_run_id,
       source_row.source_row_id,source_row.file_import_id,
       source_row.file_id,source_row.line_number,source_row.raw_row_bytes,
       source_row.raw_row_sha256,source_row.source_language,
       source_row.target_language,source_row.source_text_utf8,
       source_row.target_text_utf8
FROM source_rows AS source_row
WHERE source_row.file_import_id IN (
    SELECT file_import.file_import_id
    FROM file_imports AS file_import INDEXED BY file_imports_run_file_idx
    JOIN selected_qa AS qa ON qa.import_run_id=file_import.import_run_id
)
  AND NOT EXISTS (
      SELECT 1
      FROM wikidict_namespace_quarantines AS namespace_fact
           INDEXED BY sqlite_autoindex_wikidict_namespace_quarantines_3
      WHERE namespace_fact.qa_run_id=(SELECT qa_run_id FROM selected_qa)
        AND namespace_fact.source_row_id=source_row.source_row_id
  )
  AND (source_row.file_import_id,source_row.line_number) > (?,?)
ORDER BY source_row.file_import_id,source_row.line_number
LIMIT ?
"""

_STAGE_NAMESPACE_QUERY_SQL = """
SELECT s.source_row_id,s.file_import_id,s.line_number,
       s.source_language,s.target_language,
       s.source_text_utf8,s.target_text_utf8
FROM source_rows AS s INDEXED BY source_rows_namespace_candidate_idx
WHERE s.file_import_id IN (
    SELECT f.file_import_id
    FROM file_imports AS f INDEXED BY file_imports_run_file_idx
    WHERE f.import_run_id=?
)
  AND (
      instr(s.source_text_utf8, X'3A') > 0 OR
      (s.target_text_utf8 IS NOT NULL AND
       instr(s.target_text_utf8, X'3A') > 0)
  )
ORDER BY s.file_import_id,s.line_number
"""

_STAGE_ANOMALY_QUERY_SQL = """
SELECT s.source_row_id,s.file_import_id,s.line_number,
       s.source_text_utf8,s.target_text_utf8
FROM source_rows AS s INDEXED BY source_rows_anomaly_candidate_idx
WHERE s.file_import_id IN (
    SELECT f.file_import_id
    FROM file_imports AS f INDEXED BY file_imports_run_file_idx
    WHERE f.import_run_id=?
)
  AND s.anomaly_status='corrupt_placeholder_u0026'
ORDER BY s.file_import_id,s.line_number
"""

_STAGE_RECIPROCAL_QUERY_SQL = """
SELECT forward.source_row_id,reverse.source_row_id,
       forward.file_import_id,forward.line_number,
       reverse.file_import_id,reverse.line_number,
       forward.source_language,forward.target_language,
       forward.target_text_sha256,forward.source_text_sha256,
       reverse.target_text_sha256
FROM file_imports AS forward_file INDEXED BY file_imports_run_file_idx
JOIN source_rows AS forward
  ON forward.file_import_id=forward_file.file_import_id
JOIN source_rows AS reverse INDEXED BY source_rows_pair_source_idx
  ON reverse.row_kind='pair'
 AND reverse.source_language=forward.target_language
 AND reverse.target_language=forward.source_language
 AND reverse.source_text_sha256=forward.target_text_sha256
 AND reverse.source_text_utf8=forward.target_text_utf8
JOIN file_imports AS reverse_file
  ON reverse_file.file_import_id=reverse.file_import_id
WHERE forward_file.import_run_id=?
  AND reverse_file.import_run_id=?
  AND forward.row_kind='pair'
  AND forward.source_language < forward.target_language
  AND forward.source_text_utf8 <> reverse.target_text_utf8
ORDER BY forward.file_import_id,forward.line_number,
         reverse.file_import_id,reverse.line_number
"""


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
        raise WikidictQAError("invalid_identifier", "%s is invalid" % field)
    return value


def _bounded_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WikidictQAError("invalid_limit", "limit must be an integer")
    if value < 1 or value > MAX_QUERY_LIMIT:
        raise WikidictQAError(
            "invalid_limit", "limit must be between 1 and %d" % MAX_QUERY_LIMIT
        )
    return value


def _source_cursor(
    file_import_id: str,
    line_number: int,
    fact_ordinal: Optional[int] = None,
) -> Tuple[Any, ...]:
    """Validate a stable source-order keyset cursor."""

    if not isinstance(file_import_id, str) or "\x00" in file_import_id:
        raise WikidictQAError(
            "invalid_cursor", "after_file_import_id must be NUL-free text"
        )
    for field, value in (("after_line_number", line_number),):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise WikidictQAError(
                "invalid_cursor", "%s must be a non-negative integer" % field
            )
    if fact_ordinal is None:
        return (file_import_id, line_number)
    if (
        isinstance(fact_ordinal, bool)
        or not isinstance(fact_ordinal, int)
        or fact_ordinal < 0
    ):
        raise WikidictQAError(
            "invalid_cursor", "after_fact_ordinal must be a non-negative integer"
        )
    return (file_import_id, line_number, fact_ordinal)


_ROW_WRITE_ACTIONS = frozenset(
    action
    for action in (
        getattr(sqlite3, "SQLITE_INSERT", None),
        getattr(sqlite3, "SQLITE_UPDATE", None),
        getattr(sqlite3, "SQLITE_DELETE", None),
    )
    if action is not None
)
_MAIN_SCHEMA_WRITE_ACTIONS = frozenset(
    action
    for action in (
        getattr(sqlite3, "SQLITE_CREATE_INDEX", None),
        getattr(sqlite3, "SQLITE_CREATE_TABLE", None),
        getattr(sqlite3, "SQLITE_CREATE_TRIGGER", None),
        getattr(sqlite3, "SQLITE_CREATE_VIEW", None),
        getattr(sqlite3, "SQLITE_CREATE_VTABLE", None),
        getattr(sqlite3, "SQLITE_DROP_INDEX", None),
        getattr(sqlite3, "SQLITE_DROP_TABLE", None),
        getattr(sqlite3, "SQLITE_DROP_TRIGGER", None),
        getattr(sqlite3, "SQLITE_DROP_VIEW", None),
        getattr(sqlite3, "SQLITE_DROP_VTABLE", None),
        getattr(sqlite3, "SQLITE_ALTER_TABLE", None),
        getattr(sqlite3, "SQLITE_REINDEX", None),
        getattr(sqlite3, "SQLITE_ANALYZE", None),
        getattr(sqlite3, "SQLITE_ATTACH", None),
        getattr(sqlite3, "SQLITE_DETACH", None),
        getattr(sqlite3, "SQLITE_PRAGMA", None),
    )
    if action is not None
)
_TEMP_SCHEMA_ACTIONS = frozenset(
    action
    for action in (
        getattr(sqlite3, "SQLITE_CREATE_TEMP_INDEX", None),
        getattr(sqlite3, "SQLITE_CREATE_TEMP_TABLE", None),
        getattr(sqlite3, "SQLITE_CREATE_TEMP_TRIGGER", None),
        getattr(sqlite3, "SQLITE_CREATE_TEMP_VIEW", None),
        getattr(sqlite3, "SQLITE_DROP_TEMP_INDEX", None),
        getattr(sqlite3, "SQLITE_DROP_TEMP_TABLE", None),
        getattr(sqlite3, "SQLITE_DROP_TEMP_TRIGGER", None),
        getattr(sqlite3, "SQLITE_DROP_TEMP_VIEW", None),
    )
    if action is not None
)


def _qa_transaction_authorizer(
    action: int,
    first: Optional[str],
    _second: Optional[str],
    database: Optional[str],
    _trigger: Optional[str],
) -> int:
    """Deny all main-schema mutation outside the four append-only QA tables."""

    allowed = getattr(sqlite3, "SQLITE_OK", 0)
    denied = getattr(sqlite3, "SQLITE_DENY", 1)
    if action in _TEMP_SCHEMA_ACTIONS:
        return allowed
    if action in _ROW_WRITE_ACTIONS:
        if database == "temp":
            return allowed
        if (
            database == "main"
            and first in _QA_TABLES
            and action == getattr(sqlite3, "SQLITE_INSERT", -1)
        ):
            return allowed
        return denied
    if action in _MAIN_SCHEMA_WRITE_ACTIONS:
        if database == "temp":
            return allowed
        return denied
    return allowed


def exact_prefix_registry() -> Dict[str, Any]:
    """Return a defensive, JSON-safe copy of the closed exact registry."""

    return json.loads(canonical_json(_PREFIX_REGISTRY_CANONICAL))


def classify_legacy_title(language: str, exact_utf8: bytes) -> Dict[str, Any]:
    """Classify one exact legacy field without changing or guessing its bytes."""

    if not isinstance(language, str):
        raise WikidictQAError("invalid_language", "language must be text")
    canonical_language = language.lower()
    if canonical_language not in _PREFIX_REGISTRY:
        raise WikidictQAError(
            "unsupported_language", "language has no sealed namespace registry"
        )
    if not isinstance(exact_utf8, bytes) or not exact_utf8:
        raise WikidictQAError("invalid_title", "exact title bytes are required")
    try:
        exact_utf8.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WikidictQAError("invalid_title", "title bytes are not UTF-8") from exc
    colon = exact_utf8.find(ASCII_COLON)
    if colon < 0:
        return {
            "namespace_status": "unknown_namespace",
            "reason_code": "numeric_namespace_absent",
            "exact_prefix_utf8": None,
            "namespace_family": None,
            "quarantined": False,
            "namespace_stage_eligible": False,
            "discovery_eligible": False,
            "gap_job_eligible": False,
            "card_job_eligible": False,
        }
    exact_prefix = exact_utf8[:colon]
    family = _PREFIX_REGISTRY[canonical_language].get(exact_prefix)
    if family is not None:
        status = "quarantined_known_non_main_namespace"
        reason = "known_non_main_namespace_prefix"
    else:
        status = "quarantined_unknown_colon_prefix"
        reason = "unknown_colon_prefix"
    return {
        "namespace_status": status,
        "reason_code": reason,
        "exact_prefix_utf8": exact_prefix,
        "namespace_family": family,
        "quarantined": True,
        "namespace_stage_eligible": False,
        "discovery_eligible": False,
        "gap_job_eligible": False,
        "card_job_eligible": False,
    }


def numeric_namespace_gate(namespace: int) -> Dict[str, Any]:
    """Gate a modern row using an explicitly preserved numeric namespace.

    Namespace zero passes only this stage.  Other QA and evidence gates still
    control discovery, gap analysis, and Card candidate creation.
    """

    if isinstance(namespace, bool) or not isinstance(namespace, int) or namespace < 0:
        raise WikidictQAError(
            "numeric_namespace_required",
            "an explicit non-negative integer namespace is required",
        )
    namespace_stage_eligible = namespace == 0
    return {
        "numeric_namespace": namespace,
        "namespace_status": (
            "classified_namespace_zero"
            if namespace_stage_eligible
            else "quarantined_non_main_numeric_namespace"
        ),
        "namespace_stage_eligible": namespace_stage_eligible,
        "requires_remaining_qa": namespace_stage_eligible,
        "discovery_eligible": False,
        "gap_job_eligible": False,
        "card_job_eligible": False,
    }


def _json_fact_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"exact_hex": value.hex()}
    if value is None or isinstance(value, (str, int)):
        return value
    raise WikidictQAError("fact_digest_failed", "QA fact has an invalid value")


def _facts_digest(
    connection: sqlite3.Connection,
    tables: Sequence[Tuple[str, str, Sequence[str]]],
) -> str:
    digest = hashlib.sha256()
    digest.update(b"hapa.language.wikidict-qa-facts.v1\0")
    for logical_name, relation, columns in tables:
        digest.update(logical_name.encode("ascii") + b"\0")
        ordinal = columns.index("fact_ordinal")
        rows = connection.execute(
            "SELECT %s FROM %s ORDER BY fact_ordinal"
            % (",".join(columns), relation)
        )
        expected_ordinal = 1
        for row in rows:
            if int(row[ordinal]) != expected_ordinal:
                raise WikidictQAError(
                    "fact_ordinal_gap",
                    "%s fact ordinals are incomplete" % logical_name,
                )
            record = {
                column: _json_fact_value(row[index])
                for index, column in enumerate(columns)
            }
            encoded = canonical_json(record).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            expected_ordinal += 1
    return digest.hexdigest()


class WikidictNamespaceQA:
    """Run and query the sealed legacy WikiDict QA policy."""

    def __init__(self, corpus: CorpusStore, *, _test_fault_hook: Any = None) -> None:
        if not isinstance(corpus, CorpusStore):
            raise WikidictQAError(
                "invalid_corpus", "QA requires a co-located CorpusStore"
            )
        self.corpus = corpus
        self._test_fault_hook = _test_fault_hook

    def _fault(self, stage: str, connection: sqlite3.Connection) -> None:
        if self._test_fault_hook is not None:
            self._test_fault_hook(stage, connection)

    @staticmethod
    def _authority(
        connection: sqlite3.Connection, import_run_id: str
    ) -> sqlite3.Row:
        rows = connection.execute(
            """
            SELECT a.import_run_id,a.dataset_id,a.import_digest,a.parser_version,
                   a.truth_boundary,r.status,r.imported_rows,r.rejected_rows
            FROM import_authorities AS a
            JOIN import_runs AS r
              ON r.import_run_id=a.import_run_id AND r.dataset_id=a.dataset_id
            WHERE a.import_run_id=?
            """,
            (import_run_id,),
        ).fetchall()
        if len(rows) != 1:
            raise WikidictQAError(
                "import_authority_unavailable",
                "exact terminal WikiDict import authority is unavailable",
            )
        authority = rows[0]
        if (
            str(authority["status"]) != "verified"
            or str(authority["truth_boundary"])
            != "interwiki_title_alignment_not_lexical_equivalence"
        ):
            raise WikidictQAError(
                "import_authority_invalid", "WikiDict import is not terminal verified"
            )
        return authority

    @staticmethod
    def _output_counts(connection: sqlite3.Connection) -> Dict[str, int]:
        return {
            table: int(
                connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
            )
            for table in _PROTECTED_MAIN_TABLES
        }

    @staticmethod
    def _create_staging(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TEMP TABLE temp_wikidict_namespace_quarantines (
                namespace_quarantine_id TEXT PRIMARY KEY,
                qa_run_id TEXT NOT NULL,
                fact_ordinal INTEGER NOT NULL UNIQUE,
                source_row_id TEXT NOT NULL,
                file_import_id TEXT NOT NULL,
                line_number INTEGER NOT NULL,
                field_role TEXT NOT NULL,
                language TEXT NOT NULL,
                title_utf8_sha256 TEXT NOT NULL,
                exact_prefix_utf8 BLOB NOT NULL,
                reason_code TEXT NOT NULL,
                namespace_family TEXT,
                repair_status TEXT NOT NULL,
                discovery_eligible INTEGER NOT NULL,
                gap_job_eligible INTEGER NOT NULL,
                card_job_eligible INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TEMP TABLE temp_wikidict_anomaly_facts (
                anomaly_fact_id TEXT PRIMARY KEY,
                qa_run_id TEXT NOT NULL,
                fact_ordinal INTEGER NOT NULL UNIQUE,
                source_row_id TEXT NOT NULL,
                file_import_id TEXT NOT NULL,
                line_number INTEGER NOT NULL,
                field_role TEXT NOT NULL,
                anomaly_code TEXT NOT NULL,
                marker_utf8 BLOB NOT NULL,
                occurrence_count INTEGER NOT NULL,
                repair_status TEXT NOT NULL,
                discovery_eligible INTEGER NOT NULL,
                gap_job_eligible INTEGER NOT NULL,
                card_job_eligible INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TEMP TABLE temp_wikidict_reciprocal_disagreements (
                reciprocal_disagreement_id TEXT PRIMARY KEY,
                qa_run_id TEXT NOT NULL,
                fact_ordinal INTEGER NOT NULL UNIQUE,
                forward_source_row_id TEXT NOT NULL,
                reverse_source_row_id TEXT NOT NULL,
                forward_file_import_id TEXT NOT NULL,
                forward_line_number INTEGER NOT NULL,
                reverse_file_import_id TEXT NOT NULL,
                reverse_line_number INTEGER NOT NULL,
                language_a TEXT NOT NULL,
                language_b TEXT NOT NULL,
                shared_title_sha256 TEXT NOT NULL,
                forward_source_sha256 TEXT NOT NULL,
                reverse_target_sha256 TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                repair_status TEXT NOT NULL,
                discovery_eligible INTEGER NOT NULL,
                gap_job_eligible INTEGER NOT NULL,
                card_job_eligible INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX temp_wikidict_namespace_row_idx "
            "ON temp_wikidict_namespace_quarantines(source_row_id)"
        )
        connection.execute(
            "CREATE INDEX temp_wikidict_reciprocal_forward_idx "
            "ON temp_wikidict_reciprocal_disagreements(forward_source_row_id)"
        )
        connection.execute(
            "CREATE INDEX temp_wikidict_reciprocal_reverse_idx "
            "ON temp_wikidict_reciprocal_disagreements(reverse_source_row_id)"
        )

    @staticmethod
    def _drop_staging(connection: sqlite3.Connection) -> None:
        for table in (
            "temp_wikidict_reciprocal_disagreements",
            "temp_wikidict_anomaly_facts",
            "temp_wikidict_namespace_quarantines",
        ):
            connection.execute("DROP TABLE IF EXISTS %s" % table)

    @staticmethod
    def _stage_namespace_facts(
        connection: sqlite3.Connection, import_run_id: str, qa_run_id: str
    ) -> None:
        ordinal = 0
        rows = connection.execute(
            _STAGE_NAMESPACE_QUERY_SQL,
            (import_run_id,),
        )
        for row in rows:
            endpoints = (("source", row[3], row[5]),)
            if row[4] is not None:
                endpoints += (("target", row[4], row[6]),)
            for field_role, language, value in endpoints:
                exact = bytes(value)
                if ASCII_COLON not in exact:
                    continue
                classification = classify_legacy_title(str(language), exact)
                if not classification["quarantined"]:
                    raise WikidictQAError(
                        "namespace_classifier_mismatch",
                        "ASCII-colon title escaped namespace quarantine",
                    )
                ordinal += 1
                reason = str(classification["reason_code"])
                prefix = classification["exact_prefix_utf8"]
                assert isinstance(prefix, bytes)
                fact_id = stable_id(
                    "wikidict-namespace-quarantine",
                    qa_run_id,
                    str(row[0]),
                    field_role,
                    reason,
                    prefix,
                )
                connection.execute(
                    """
                    INSERT INTO temp_wikidict_namespace_quarantines(
                        namespace_quarantine_id,qa_run_id,fact_ordinal,
                        source_row_id,file_import_id,line_number,
                        field_role,language,title_utf8_sha256,
                        exact_prefix_utf8,reason_code,namespace_family,
                        repair_status,discovery_eligible,gap_job_eligible,
                        card_job_eligible
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        fact_id,
                        qa_run_id,
                        ordinal,
                        str(row[0]),
                        str(row[1]),
                        int(row[2]),
                        field_role,
                        str(language),
                        _sha256(exact),
                        prefix,
                        reason,
                        classification["namespace_family"],
                        "retained_exact_no_prefix_stripping",
                        0,
                        0,
                        0,
                    ),
                )

    @staticmethod
    def _stage_anomaly_facts(
        connection: sqlite3.Connection, import_run_id: str, qa_run_id: str
    ) -> None:
        ordinal = 0
        rows = connection.execute(
            _STAGE_ANOMALY_QUERY_SQL,
            (import_run_id,),
        )
        for row in rows:
            facts = 0
            endpoints = (("source", row[3]),)
            if row[4] is not None:
                endpoints += (("target", row[4]),)
            for field_role, value in endpoints:
                exact = bytes(value)
                occurrences = exact.count(CORRUPT_PLACEHOLDER)
                if occurrences == 0:
                    continue
                facts += 1
                ordinal += 1
                fact_id = stable_id(
                    "wikidict-anomaly-fact",
                    qa_run_id,
                    str(row[0]),
                    field_role,
                    "corrupt_placeholder_u0026",
                )
                connection.execute(
                    """
                    INSERT INTO temp_wikidict_anomaly_facts(
                        anomaly_fact_id,qa_run_id,fact_ordinal,source_row_id,
                        file_import_id,line_number,field_role,anomaly_code,
                        marker_utf8,occurrence_count,
                        repair_status,discovery_eligible,gap_job_eligible,
                        card_job_eligible
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        fact_id,
                        qa_run_id,
                        ordinal,
                        str(row[0]),
                        str(row[1]),
                        int(row[2]),
                        field_role,
                        "corrupt_placeholder_u0026",
                        CORRUPT_PLACEHOLDER,
                        occurrences,
                        "retained_exact_no_auto_repair",
                        0,
                        0,
                        0,
                    ),
                )
            if facts == 0:
                raise WikidictQAError(
                    "anomaly_classifier_mismatch",
                    "parser anomaly lacks the exact retained marker",
                )

    @staticmethod
    def _stage_reciprocal_facts(
        connection: sqlite3.Connection, import_run_id: str, qa_run_id: str
    ) -> None:
        ordinal = 0
        rows = connection.execute(
            _STAGE_RECIPROCAL_QUERY_SQL,
            (import_run_id, import_run_id),
        )
        for row in rows:
            ordinal += 1
            fact_id = stable_id(
                "wikidict-reciprocal-disagreement",
                qa_run_id,
                str(row[0]),
                str(row[1]),
            )
            connection.execute(
                """
                INSERT INTO temp_wikidict_reciprocal_disagreements(
                    reciprocal_disagreement_id,qa_run_id,fact_ordinal,
                    forward_source_row_id,reverse_source_row_id,
                    forward_file_import_id,forward_line_number,
                    reverse_file_import_id,reverse_line_number,
                    language_a,language_b,shared_title_sha256,
                    forward_source_sha256,reverse_target_sha256,reason_code,
                    repair_status,discovery_eligible,gap_job_eligible,
                    card_job_eligible
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    fact_id,
                    qa_run_id,
                    ordinal,
                    str(row[0]),
                    str(row[1]),
                    str(row[2]),
                    int(row[3]),
                    str(row[4]),
                    int(row[5]),
                    str(row[6]),
                    str(row[7]),
                    str(row[8]),
                    str(row[9]),
                    str(row[10]),
                    "reciprocal_target_disagreement",
                    "retained_exact_no_auto_repair",
                    0,
                    0,
                    0,
                ),
            )

    @staticmethod
    def _counts(
        connection: sqlite3.Connection, import_run_id: str
    ) -> Dict[str, int]:
        physical_rows = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM file_imports AS f
                JOIN source_rows AS s ON s.file_import_id=f.file_import_id
                WHERE f.import_run_id=?
                """,
                (import_run_id,),
            ).fetchone()[0]
        )
        namespace_fact_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM temp_wikidict_namespace_quarantines"
            ).fetchone()[0]
        )
        namespace_quarantined_rows = int(
            connection.execute(
                """
                SELECT COUNT(DISTINCT source_row_id)
                FROM temp_wikidict_namespace_quarantines
                """
            ).fetchone()[0]
        )
        known_non_main_rows = int(
            connection.execute(
                """
                SELECT COUNT(DISTINCT source_row_id)
                FROM temp_wikidict_namespace_quarantines
                WHERE reason_code='known_non_main_namespace_prefix'
                """
            ).fetchone()[0]
        )
        unknown_colon_rows = int(
            connection.execute(
                """
                SELECT COUNT(DISTINCT source_row_id)
                FROM temp_wikidict_namespace_quarantines
                WHERE reason_code='unknown_colon_prefix'
                """
            ).fetchone()[0]
        )
        anomaly_fact_count, anomaly_rows, anomaly_occurrences = tuple(
            int(value or 0)
            for value in connection.execute(
                """
                SELECT COUNT(*),COUNT(DISTINCT source_row_id),
                       COALESCE(SUM(occurrence_count),0)
                FROM temp_wikidict_anomaly_facts
                """
            ).fetchone()
        )
        reciprocal_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM temp_wikidict_reciprocal_disagreements"
            ).fetchone()[0]
        )
        reciprocal_members = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT forward_source_row_id AS source_row_id
                    FROM temp_wikidict_reciprocal_disagreements
                    UNION
                    SELECT reverse_source_row_id AS source_row_id
                    FROM temp_wikidict_reciprocal_disagreements
                )
                """
            ).fetchone()[0]
        )
        quarantined_rows = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT s.source_row_id
                    FROM file_imports AS f
                    JOIN source_rows AS s ON s.file_import_id=f.file_import_id
                    WHERE f.import_run_id=?
                      AND s.semantic_eligibility <> 'namespace_review_required'
                    UNION
                    SELECT source_row_id
                    FROM temp_wikidict_namespace_quarantines
                    UNION
                    SELECT forward_source_row_id
                    FROM temp_wikidict_reciprocal_disagreements
                    UNION
                    SELECT reverse_source_row_id
                    FROM temp_wikidict_reciprocal_disagreements
                )
                """,
                (import_run_id,),
            ).fetchone()[0]
        )
        return {
            "physical_rows": physical_rows,
            "classified_namespace_zero_rows": 0,
            "namespace_quarantined_rows": namespace_quarantined_rows,
            "known_non_main_namespace_rows": known_non_main_rows,
            "unknown_colon_prefix_rows": unknown_colon_rows,
            "unknown_namespace_rows": physical_rows - namespace_quarantined_rows,
            "quarantined_rows": quarantined_rows,
            "namespace_fact_count": namespace_fact_count,
            "anomaly_fact_count": anomaly_fact_count,
            "anomaly_rows": anomaly_rows,
            "anomaly_occurrences": anomaly_occurrences,
            "reciprocal_disagreement_count": reciprocal_count,
            "reciprocal_member_rows": reciprocal_members,
            "discovery_eligible_rows": 0,
            "gap_job_eligible_rows": 0,
            "card_job_eligible_rows": 0,
        }

    @staticmethod
    def _insert_terminal_run(
        connection: sqlite3.Connection,
        authority: sqlite3.Row,
        qa_run_id: str,
        counts: Mapping[str, int],
        facts_sha256: str,
        receipt_json: str,
        receipt_sha256: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO wikidict_qa_runs(
                qa_run_id,import_run_id,dataset_id,source_import_digest,
                source_parser_version,policy_version,prefix_registry_sha256,
                physical_rows,classified_namespace_zero_rows,
                namespace_quarantined_rows,known_non_main_namespace_rows,
                unknown_colon_prefix_rows,unknown_namespace_rows,
                quarantined_rows,namespace_fact_count,anomaly_fact_count,
                anomaly_rows,anomaly_occurrences,
                reciprocal_disagreement_count,reciprocal_member_rows,
                discovery_eligible_rows,gap_job_eligible_rows,
                card_job_eligible_rows,facts_sha256,receipt_sha256,
                receipt_json,status
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                qa_run_id,
                str(authority["import_run_id"]),
                str(authority["dataset_id"]),
                str(authority["import_digest"]),
                str(authority["parser_version"]),
                QA_POLICY_VERSION,
                PREFIX_REGISTRY_SHA256,
                counts["physical_rows"],
                counts["classified_namespace_zero_rows"],
                counts["namespace_quarantined_rows"],
                counts["known_non_main_namespace_rows"],
                counts["unknown_colon_prefix_rows"],
                counts["unknown_namespace_rows"],
                counts["quarantined_rows"],
                counts["namespace_fact_count"],
                counts["anomaly_fact_count"],
                counts["anomaly_rows"],
                counts["anomaly_occurrences"],
                counts["reciprocal_disagreement_count"],
                counts["reciprocal_member_rows"],
                counts["discovery_eligible_rows"],
                counts["gap_job_eligible_rows"],
                counts["card_job_eligible_rows"],
                facts_sha256,
                receipt_sha256,
                receipt_json,
                "verified_with_quarantine",
            ),
        )

    @staticmethod
    def _publish_facts(connection: sqlite3.Connection) -> None:
        for permanent, columns in _FACT_TABLES:
            temporary = "temp_" + permanent
            column_list = ",".join(columns)
            connection.execute(
                "INSERT INTO %s(%s) SELECT %s FROM %s ORDER BY fact_ordinal"
                % (permanent, column_list, column_list, temporary)
            )

    @staticmethod
    def _stored_counts(row: sqlite3.Row) -> Dict[str, int]:
        fields = (
            "physical_rows",
            "classified_namespace_zero_rows",
            "namespace_quarantined_rows",
            "known_non_main_namespace_rows",
            "unknown_colon_prefix_rows",
            "unknown_namespace_rows",
            "quarantined_rows",
            "namespace_fact_count",
            "anomaly_fact_count",
            "anomaly_rows",
            "anomaly_occurrences",
            "reciprocal_disagreement_count",
            "reciprocal_member_rows",
            "discovery_eligible_rows",
            "gap_job_eligible_rows",
            "card_job_eligible_rows",
        )
        return {field: int(row[field]) for field in fields}

    @staticmethod
    def _expected_qa_run_id(authority: sqlite3.Row) -> str:
        return stable_id(
            "wikidict-qa-run",
            str(authority["import_run_id"]),
            str(authority["import_digest"]),
            QA_POLICY_VERSION,
            PREFIX_REGISTRY_SHA256,
        )

    @staticmethod
    def _build_receipt(
        authority: sqlite3.Row,
        qa_run_id: str,
        counts: Mapping[str, int],
        facts_sha256: str,
    ) -> Dict[str, Any]:
        return {
            "schema_version": QA_RECEIPT_SCHEMA,
            "qa_run_id": qa_run_id,
            "status": "verified_with_quarantine",
            "source": {
                "import_run_id": str(authority["import_run_id"]),
                "dataset_id": str(authority["dataset_id"]),
                "import_digest": str(authority["import_digest"]),
                "parser_version": str(authority["parser_version"]),
                "truth_boundary": str(authority["truth_boundary"]),
            },
            "policy": {
                "policy_version": QA_POLICY_VERSION,
                "prefix_registry_version": PREFIX_REGISTRY_VERSION,
                "prefix_registry_sha256": PREFIX_REGISTRY_SHA256,
                "legacy_numeric_namespace": "absent_never_inferred",
                "modern_numeric_namespace": "explicit_zero_only",
                "prefix_matching": "exact_utf8_before_first_ascii_colon",
                "normalization": "none",
                "case_folding": "none",
                "trimming": "none",
                "translation": "none",
                "space_underscore_substitution": "none",
                "auto_repair": "none",
            },
            "counts": dict(counts),
            "facts_sha256": facts_sha256,
            "output_deltas": {table: 0 for table in _PROTECTED_MAIN_TABLES},
            "limitations": list(_LIMITATIONS),
        }

    @classmethod
    def _verify_fact_ids_and_scope(
        cls,
        connection: sqlite3.Connection,
        qa_run_id: str,
        import_run_id: str,
        counts: Mapping[str, int],
    ) -> None:
        namespace_seen = 0
        for fact in connection.execute(
            """
            SELECT fact.*,source_row.source_language,source_row.target_language,
                   source_row.source_text_utf8,source_row.target_text_utf8,
                   source_row.file_import_id AS row_file_import_id,
                   source_row.line_number AS row_line_number
            FROM wikidict_namespace_quarantines AS fact
            JOIN source_rows AS source_row
              ON source_row.source_row_id=fact.source_row_id
            JOIN file_imports AS file_import
              ON file_import.file_import_id=source_row.file_import_id
             AND file_import.import_run_id=?
            WHERE fact.qa_run_id=? ORDER BY fact.fact_ordinal
            """,
            (import_run_id, qa_run_id),
        ):
            namespace_seen += 1
            role = str(fact["field_role"])
            if role == "source":
                language = fact["source_language"]
                exact = bytes(fact["source_text_utf8"])
            else:
                language = fact["target_language"]
                target = fact["target_text_utf8"]
                if language is None or target is None:
                    raise WikidictQAError(
                        "qa_namespace_fact_scope_mismatch",
                        "namespace target fact has no exact target",
                    )
                exact = bytes(target)
            classification = classify_legacy_title(str(language), exact)
            if (
                not classification["quarantined"]
                or not isinstance(classification["exact_prefix_utf8"], bytes)
            ):
                raise WikidictQAError(
                    "qa_namespace_fact_identity_mismatch",
                    "namespace fact points at an endpoint without an ASCII-colon quarantine",
                )
            expected_id = stable_id(
                "wikidict-namespace-quarantine",
                qa_run_id,
                str(fact["source_row_id"]),
                role,
                str(classification["reason_code"]),
                classification["exact_prefix_utf8"],
            )
            if (
                fact["namespace_quarantine_id"] != expected_id
                or fact["file_import_id"] != fact["row_file_import_id"]
                or int(fact["line_number"]) != int(fact["row_line_number"])
                or fact["language"] != language
                or fact["title_utf8_sha256"] != _sha256(exact)
                or bytes(fact["exact_prefix_utf8"])
                != classification["exact_prefix_utf8"]
                or fact["reason_code"] != classification["reason_code"]
                or fact["namespace_family"] != classification["namespace_family"]
                or int(fact["fact_ordinal"]) != namespace_seen
            ):
                raise WikidictQAError(
                    "qa_namespace_fact_identity_mismatch",
                    "namespace fact identity or source scope mismatches",
                )
        if namespace_seen != counts["namespace_fact_count"]:
            raise WikidictQAError(
                "qa_namespace_fact_closure_mismatch",
                "namespace fact closure mismatches",
            )

        anomaly_seen = 0
        for fact in connection.execute(
            """
            SELECT fact.*,source_row.source_text_utf8,
                   source_row.target_text_utf8,
                   source_row.file_import_id AS row_file_import_id,
                   source_row.line_number AS row_line_number
            FROM wikidict_anomaly_facts AS fact
            JOIN source_rows AS source_row
              ON source_row.source_row_id=fact.source_row_id
            JOIN file_imports AS file_import
              ON file_import.file_import_id=source_row.file_import_id
             AND file_import.import_run_id=?
            WHERE fact.qa_run_id=? ORDER BY fact.fact_ordinal
            """,
            (import_run_id, qa_run_id),
        ):
            anomaly_seen += 1
            role = str(fact["field_role"])
            value = (
                fact["source_text_utf8"]
                if role == "source"
                else fact["target_text_utf8"]
            )
            if value is None:
                raise WikidictQAError(
                    "qa_anomaly_fact_scope_mismatch",
                    "anomaly target fact has no exact target",
                )
            exact = bytes(value)
            expected_id = stable_id(
                "wikidict-anomaly-fact",
                qa_run_id,
                str(fact["source_row_id"]),
                role,
                "corrupt_placeholder_u0026",
            )
            if (
                fact["anomaly_fact_id"] != expected_id
                or fact["file_import_id"] != fact["row_file_import_id"]
                or int(fact["line_number"]) != int(fact["row_line_number"])
                or bytes(fact["marker_utf8"]) != CORRUPT_PLACEHOLDER
                or int(fact["occurrence_count"])
                != exact.count(CORRUPT_PLACEHOLDER)
                or int(fact["fact_ordinal"]) != anomaly_seen
            ):
                raise WikidictQAError(
                    "qa_anomaly_fact_identity_mismatch",
                    "anomaly fact identity or source scope mismatches",
                )
        if anomaly_seen != counts["anomaly_fact_count"]:
            raise WikidictQAError(
                "qa_anomaly_fact_closure_mismatch", "anomaly fact closure mismatches"
            )

        reciprocal_seen = 0
        for fact in connection.execute(
            """
            SELECT fact.*,
                   forward_row.file_import_id AS actual_forward_file_import_id,
                   forward_row.line_number AS actual_forward_line_number,
                   forward_row.source_language AS forward_source_language,
                   forward_row.target_language AS forward_target_language,
                   forward_row.source_text_sha256 AS actual_forward_source_sha256,
                   forward_row.target_text_sha256 AS actual_shared_sha256,
                   forward_row.target_text_utf8 AS shared_title_utf8,
                   reverse_row.file_import_id AS actual_reverse_file_import_id,
                   reverse_row.line_number AS actual_reverse_line_number,
                   reverse_row.source_language AS reverse_source_language,
                   reverse_row.target_language AS reverse_target_language,
                   reverse_row.source_text_utf8 AS reverse_source_utf8,
                   reverse_row.target_text_sha256 AS actual_reverse_target_sha256,
                   reverse_row.target_text_utf8 AS reverse_target_utf8
            FROM wikidict_reciprocal_disagreements AS fact
            JOIN source_rows AS forward_row
              ON forward_row.source_row_id=fact.forward_source_row_id
            JOIN file_imports AS forward_file
              ON forward_file.file_import_id=forward_row.file_import_id
             AND forward_file.import_run_id=?
            JOIN source_rows AS reverse_row
              ON reverse_row.source_row_id=fact.reverse_source_row_id
            JOIN file_imports AS reverse_file
              ON reverse_file.file_import_id=reverse_row.file_import_id
             AND reverse_file.import_run_id=?
            WHERE fact.qa_run_id=? ORDER BY fact.fact_ordinal
            """,
            (import_run_id, import_run_id, qa_run_id),
        ):
            reciprocal_seen += 1
            expected_id = stable_id(
                "wikidict-reciprocal-disagreement",
                qa_run_id,
                str(fact["forward_source_row_id"]),
                str(fact["reverse_source_row_id"]),
            )
            if (
                fact["reciprocal_disagreement_id"] != expected_id
                or fact["forward_file_import_id"]
                != fact["actual_forward_file_import_id"]
                or int(fact["forward_line_number"])
                != int(fact["actual_forward_line_number"])
                or fact["reverse_file_import_id"]
                != fact["actual_reverse_file_import_id"]
                or int(fact["reverse_line_number"])
                != int(fact["actual_reverse_line_number"])
                or fact["language_a"] != fact["forward_source_language"]
                or fact["language_b"] != fact["forward_target_language"]
                or fact["reverse_source_language"] != fact["language_b"]
                or fact["reverse_target_language"] != fact["language_a"]
                or bytes(fact["shared_title_utf8"])
                != bytes(fact["reverse_source_utf8"])
                or bytes(fact["shared_title_utf8"])
                == bytes(fact["reverse_target_utf8"])
                or fact["shared_title_sha256"] != fact["actual_shared_sha256"]
                or fact["forward_source_sha256"]
                != fact["actual_forward_source_sha256"]
                or fact["reverse_target_sha256"]
                != fact["actual_reverse_target_sha256"]
                or int(fact["fact_ordinal"]) != reciprocal_seen
            ):
                raise WikidictQAError(
                    "qa_reciprocal_fact_identity_mismatch",
                    "reciprocal fact identity or source scope mismatches",
                )
        if reciprocal_seen != counts["reciprocal_disagreement_count"]:
            raise WikidictQAError(
                "qa_reciprocal_fact_closure_mismatch",
                "reciprocal fact closure mismatches",
            )

    @classmethod
    def _verify_receipt_closure(
        cls, connection: sqlite3.Connection, qa_run_id: str
    ) -> Dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM wikidict_qa_runs WHERE qa_run_id=?", (qa_run_id,)
        ).fetchone()
        if row is None:
            raise WikidictQAError("qa_run_not_found", "WikiDict QA run was not found")
        authority = cls._authority(connection, str(row["import_run_id"]))
        expected_qa_run_id = cls._expected_qa_run_id(authority)
        counts = cls._stored_counts(row)
        if (
            qa_run_id != expected_qa_run_id
            or row["dataset_id"] != authority["dataset_id"]
            or row["source_import_digest"] != authority["import_digest"]
            or row["source_parser_version"] != authority["parser_version"]
            or row["policy_version"] != QA_POLICY_VERSION
            or row["prefix_registry_sha256"] != PREFIX_REGISTRY_SHA256
            or row["status"] != "verified_with_quarantine"
            or counts["physical_rows"] != int(authority["imported_rows"])
        ):
            raise WikidictQAError(
                "qa_run_authority_mismatch", "WikiDict QA run authority mismatches"
            )
        for table, count_field in (
            ("wikidict_namespace_quarantines", "namespace_fact_count"),
            ("wikidict_anomaly_facts", "anomaly_fact_count"),
            (
                "wikidict_reciprocal_disagreements",
                "reciprocal_disagreement_count",
            ),
        ):
            count, minimum, maximum, distinct_ordinals = connection.execute(
                """
                SELECT COUNT(*),MIN(fact_ordinal),MAX(fact_ordinal),
                       COUNT(DISTINCT fact_ordinal)
                FROM %s WHERE qa_run_id=?
                """
                % table,
                (qa_run_id,),
            ).fetchone()
            expected = counts[count_field]
            if (
                int(count) != expected
                or int(distinct_ordinals) != expected
                or (expected == 0 and (minimum is not None or maximum is not None))
                or (expected > 0 and (int(minimum) != 1 or int(maximum) != expected))
            ):
                raise WikidictQAError(
                    "qa_fact_closure_mismatch", "%s fact closure mismatches" % table
                )
        cls._verify_fact_ids_and_scope(
            connection, qa_run_id, str(authority["import_run_id"]), counts
        )
        scoped_tables = tuple(
            (
                table,
                "(SELECT %s FROM %s WHERE qa_run_id=%s)"
                % (
                    ",".join(columns),
                    table,
                    "'" + qa_run_id.replace("'", "''") + "'",
                ),
                columns,
            )
            for table, columns in _FACT_TABLES
        )
        actual_facts_sha256 = _facts_digest(connection, scoped_tables)
        if actual_facts_sha256 != row["facts_sha256"]:
            raise WikidictQAError(
                "qa_fact_digest_mismatch", "WikiDict QA facts digest mismatches"
            )
        expected_receipt = cls._build_receipt(
            authority, qa_run_id, counts, actual_facts_sha256
        )
        expected_json = canonical_json(expected_receipt)
        if str(row["receipt_json"]) != expected_json:
            raise WikidictQAError(
                "qa_receipt_reconstruction_mismatch",
                "WikiDict QA closed receipt mismatches exact reconstruction",
            )
        if str(row["receipt_sha256"]) != _sha256(expected_json.encode("utf-8")):
            raise WikidictQAError(
                "qa_receipt_digest_mismatch", "WikiDict QA receipt digest mismatches"
            )
        try:
            parsed = json.loads(str(row["receipt_json"]))
        except json.JSONDecodeError as exc:
            raise WikidictQAError(
                "qa_receipt_invalid", "WikiDict QA receipt is not valid JSON"
            ) from exc
        if parsed != expected_receipt:
            raise WikidictQAError(
                "qa_receipt_reconstruction_mismatch",
                "WikiDict QA receipt keys or nested values mismatch",
            )
        return expected_receipt

    @classmethod
    def _compare_staged_to_stored(
        cls, connection: sqlite3.Connection, qa_run_id: str
    ) -> None:
        for permanent, columns in _FACT_TABLES:
            temporary = "temp_" + permanent
            projection = ",".join(columns)
            missing = connection.execute(
                "SELECT %s FROM %s EXCEPT SELECT %s FROM %s WHERE qa_run_id=? LIMIT 1"
                % (projection, temporary, projection, permanent),
                (qa_run_id,),
            ).fetchone()
            extra = connection.execute(
                "SELECT %s FROM %s WHERE qa_run_id=? EXCEPT SELECT %s FROM %s LIMIT 1"
                % (projection, permanent, projection, temporary),
                (qa_run_id,),
            ).fetchone()
            if missing is not None or extra is not None:
                raise WikidictQAError(
                    "qa_expected_fact_set_mismatch",
                    "%s differs from independently rederived facts" % permanent,
                )

    @classmethod
    def _verify_full_integrity(
        cls, connection: sqlite3.Connection, qa_run_id: str
    ) -> Dict[str, Any]:
        cls._verify_receipt_closure(connection, qa_run_id)
        row = connection.execute(
            "SELECT * FROM wikidict_qa_runs WHERE qa_run_id=?", (qa_run_id,)
        ).fetchone()
        assert row is not None
        authority = cls._authority(connection, str(row["import_run_id"]))
        cls._drop_staging(connection)
        try:
            cls._create_staging(connection)
            cls._stage_namespace_facts(connection, str(row["import_run_id"]), qa_run_id)
            cls._stage_anomaly_facts(connection, str(row["import_run_id"]), qa_run_id)
            cls._stage_reciprocal_facts(connection, str(row["import_run_id"]), qa_run_id)
            expected_counts = cls._counts(connection, str(row["import_run_id"]))
            expected_facts_sha256 = _facts_digest(
                connection,
                tuple(
                    (table, "temp_" + table, columns)
                    for table, columns in _FACT_TABLES
                ),
            )
            if expected_counts != cls._stored_counts(row):
                raise WikidictQAError(
                    "qa_expected_count_mismatch",
                    "stored counts differ from independently rederived source facts",
                )
            if expected_facts_sha256 != row["facts_sha256"]:
                raise WikidictQAError(
                    "qa_expected_fact_digest_mismatch",
                    "stored digest differs from independently rederived source facts",
                )
            cls._compare_staged_to_stored(connection, qa_run_id)
            expected_receipt = cls._build_receipt(
                authority, qa_run_id, expected_counts, expected_facts_sha256
            )
            expected_json = canonical_json(expected_receipt)
            if (
                expected_json != row["receipt_json"]
                or _sha256(expected_json.encode("utf-8")) != row["receipt_sha256"]
            ):
                raise WikidictQAError(
                    "qa_expected_receipt_mismatch",
                    "closed receipt differs from independent source reconstruction",
                )
            return expected_receipt
        finally:
            cls._drop_staging(connection)

    def run_legacy(self, import_run_id: str) -> Dict[str, Any]:
        """Run the sealed QA policy once and return its deterministic receipt."""

        import_run_id = _require_id(import_run_id, "import_run_id")
        connection = self.corpus.connect()
        authorizer_installed = False
        try:
            connection.execute("BEGIN IMMEDIATE")
            authority = self._authority(connection, import_run_id)
            qa_run_id = self._expected_qa_run_id(authority)
            existing = connection.execute(
                "SELECT qa_run_id FROM wikidict_qa_runs WHERE qa_run_id=?",
                (qa_run_id,),
            ).fetchone()
            if existing is not None:
                receipt = self._verify_receipt_closure(connection, qa_run_id)
                connection.rollback()
                return receipt
            connection.set_authorizer(_qa_transaction_authorizer)
            authorizer_installed = True
            self._fault("authorizer_installed", connection)
            outputs_before = self._output_counts(connection)
            self._create_staging(connection)
            self._stage_namespace_facts(connection, import_run_id, qa_run_id)
            self._stage_anomaly_facts(connection, import_run_id, qa_run_id)
            self._stage_reciprocal_facts(connection, import_run_id, qa_run_id)
            self._fault("facts_staged", connection)
            counts = self._counts(connection, import_run_id)
            if counts["physical_rows"] != int(authority["imported_rows"]):
                raise WikidictQAError(
                    "qa_source_row_count_mismatch",
                    "physical rows do not match the terminal import receipt",
                )
            temporary_tables = tuple(
                (table, "temp_" + table, columns)
                for table, columns in _FACT_TABLES
            )
            facts_sha256 = _facts_digest(connection, temporary_tables)
            outputs_after = self._output_counts(connection)
            if outputs_after != outputs_before:
                raise WikidictQAError(
                    "qa_output_boundary_breach",
                    "QA modified a title, edge, opportunity, or Card input table",
                )
            output_deltas = {
                table: outputs_after[table] - outputs_before[table]
                for table in _PROTECTED_MAIN_TABLES
            }
            if any(output_deltas.values()):
                raise WikidictQAError(
                    "qa_output_boundary_breach",
                    "QA changed a protected main-schema table",
                )
            receipt = self._build_receipt(
                authority, qa_run_id, counts, facts_sha256
            )
            receipt_json = canonical_json(receipt)
            receipt_sha256 = _sha256(receipt_json.encode("utf-8"))
            self._insert_terminal_run(
                connection,
                authority,
                qa_run_id,
                counts,
                facts_sha256,
                receipt_json,
                receipt_sha256,
            )
            self._publish_facts(connection)
            self._fault("facts_published", connection)
            verified = self._verify_receipt_closure(connection, qa_run_id)
            connection.commit()
            return verified
        except WikidictQAError:
            connection.rollback()
            raise
        except (CorpusError, sqlite3.Error) as exc:
            connection.rollback()
            raise WikidictQAError(
                "qa_transaction_failed", "WikiDict QA transaction failed closed"
            ) from exc
        except Exception:
            connection.rollback()
            raise
        finally:
            if authorizer_installed:
                connection.set_authorizer(None)
            connection.close()

    def get_report(self, qa_run_id: str) -> Dict[str, Any]:
        """Return a verified report envelope for one immutable QA run."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        connection = self.corpus.connect()
        try:
            connection.execute("BEGIN")
            receipt = self._verify_receipt_closure(connection, qa_run_id)
            report = {
                "schema_version": QA_REPORT_SCHEMA,
                "ok": True,
                "qa_run_id": qa_run_id,
                "status": receipt["status"],
                "integrity_tier": "receipt_closure",
                "counts": receipt["counts"],
                "policy": receipt["policy"],
                "facts_sha256": receipt["facts_sha256"],
                "output_deltas": receipt["output_deltas"],
                "limitations": receipt["limitations"],
            }
            connection.rollback()
            return report
        finally:
            connection.close()

    @staticmethod
    def _require_qa_run(connection: sqlite3.Connection, qa_run_id: str) -> None:
        if connection.execute(
            "SELECT 1 FROM wikidict_qa_runs WHERE qa_run_id=?", (qa_run_id,)
        ).fetchone() is None:
            raise WikidictQAError(
                "qa_run_not_found", "WikiDict QA run was not found"
            )

    @staticmethod
    def _single_row_evidence(row: sqlite3.Row) -> Dict[str, Any]:
        record = dict(row)
        for flag in (
            "discovery_eligible",
            "gap_job_eligible",
            "card_job_eligible",
        ):
            if flag in record:
                record[flag] = bool(record[flag])
        record["cursor"] = {
            "file_import_id": str(row["file_import_id"]),
            "line_number": int(row["line_number"]),
            "fact_ordinal": int(row["fact_ordinal"]),
        }
        return record

    def query_namespace_quarantines(
        self,
        qa_run_id: str,
        *,
        reason_code: Optional[str] = None,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        after_fact_ordinal: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return namespace facts in indexed source order."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        if reason_code is not None:
            reason_code = _require_id(reason_code, "reason_code")
        cursor = _source_cursor(
            after_file_import_id, after_line_number, after_fact_ordinal
        )
        limit = _bounded_limit(limit)
        if reason_code is None:
            sql = _NAMESPACE_QUERY_BASE.format(
                index_name="wikidict_namespace_quarantines_source_order_idx",
                reason_clause="",
            )
            parameters: Tuple[Any, ...] = (qa_run_id,) + cursor + (limit,)
        else:
            sql = _NAMESPACE_QUERY_BASE.format(
                index_name="wikidict_namespace_quarantines_run_reason_idx",
                reason_clause="AND fact.reason_code=?",
            )
            parameters = (qa_run_id, reason_code) + cursor + (limit,)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            return [
                self._single_row_evidence(row)
                for row in connection.execute(sql, parameters).fetchall()
            ]
        finally:
            connection.close()

    def query_anomaly_facts(
        self,
        qa_run_id: str,
        *,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        after_fact_ordinal: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return corrupt-marker facts in indexed source order."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        cursor = _source_cursor(
            after_file_import_id, after_line_number, after_fact_ordinal
        )
        limit = _bounded_limit(limit)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            return [
                self._single_row_evidence(row)
                for row in connection.execute(
                    _ANOMALY_QUERY_SQL, (qa_run_id,) + cursor + (limit,)
                ).fetchall()
            ]
        finally:
            connection.close()

    def query_reciprocal_disagreements(
        self,
        qa_run_id: str,
        *,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        after_fact_ordinal: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return paired exact rows for reciprocal disagreements."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        cursor = _source_cursor(
            after_file_import_id, after_line_number, after_fact_ordinal
        )
        limit = _bounded_limit(limit)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            results: List[Dict[str, Any]] = []
            for row in connection.execute(
                _RECIPROCAL_QUERY_SQL, (qa_run_id,) + cursor + (limit,)
            ):
                record = dict(row)
                record["fact_kind"] = "reciprocal_disagreement"
                for flag in (
                    "discovery_eligible",
                    "gap_job_eligible",
                    "card_job_eligible",
                ):
                    record[flag] = bool(record[flag])
                record["cursor"] = {
                    "file_import_id": str(row["forward_file_import_id"]),
                    "line_number": int(row["forward_line_number"]),
                    "fact_ordinal": int(row["fact_ordinal"]),
                }
                results.append(record)
            return results
        finally:
            connection.close()

    def query_source_conflicts(
        self,
        qa_run_id: str,
        *,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return parser-classified source conflicts in source order."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        cursor = _source_cursor(after_file_import_id, after_line_number)
        limit = _bounded_limit(limit)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            results: List[Dict[str, Any]] = []
            for row in connection.execute(
                _SOURCE_CONFLICT_QUERY_SQL, (qa_run_id,) + cursor + (limit,)
            ):
                record = dict(row)
                record.update(
                    {
                        "fact_kind": "source_conflict",
                        "reason_code": "within_file_source_target_conflict",
                        "discovery_eligible": False,
                        "gap_job_eligible": False,
                        "card_job_eligible": False,
                        "cursor": {
                            "file_import_id": str(row["file_import_id"]),
                            "line_number": int(row["line_number"]),
                        },
                    }
                )
                results.append(record)
            return results
        finally:
            connection.close()

    def query_unknown_namespace(
        self,
        qa_run_id: str,
        *,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Explicitly return legacy rows with no quarantined ASCII-colon endpoint."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        cursor = _source_cursor(after_file_import_id, after_line_number)
        limit = _bounded_limit(limit)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            results: List[Dict[str, Any]] = []
            for row in connection.execute(
                _UNKNOWN_NAMESPACE_QUERY_SQL, (qa_run_id,) + cursor + (limit,)
            ):
                record = dict(row)
                record.update(
                    {
                        "fact_kind": "namespace_unknown",
                        "reason_code": "numeric_namespace_absent",
                        "discovery_eligible": False,
                        "gap_job_eligible": False,
                        "card_job_eligible": False,
                        "cursor": {
                            "file_import_id": str(row["file_import_id"]),
                            "line_number": int(row["line_number"]),
                        },
                    }
                )
                results.append(record)
            return results
        finally:
            connection.close()

    def query_legacy_gate(
        self,
        qa_run_id: str,
        *,
        after_file_import_id: str = "",
        after_line_number: int = 0,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        """Return the zero-valued legacy row gate in indexed source order."""

        qa_run_id = _require_id(qa_run_id, "qa_run_id")
        cursor = _source_cursor(after_file_import_id, after_line_number)
        limit = _bounded_limit(limit)
        connection = self.corpus.connect()
        try:
            self._require_qa_run(connection, qa_run_id)
            rows = connection.execute(
                _LEGACY_GATE_QUERY_SQL, (qa_run_id,) + cursor + (limit,)
            ).fetchall()
            results = []
            for row in rows:
                record = dict(row)
                record["cursor"] = {
                    "file_import_id": str(row["file_import_id"]),
                    "line_number": int(row["line_number"]),
                }
                results.append(record)
            return results
        finally:
            connection.close()

    def query_plan_audit(self) -> Dict[str, Any]:
        """Assert the actual public source-order API SQL uses bounded indexes."""

        namespace_all = _NAMESPACE_QUERY_BASE.format(
            index_name="wikidict_namespace_quarantines_source_order_idx",
            reason_clause="",
        )
        namespace_reason = _NAMESPACE_QUERY_BASE.format(
            index_name="wikidict_namespace_quarantines_run_reason_idx",
            reason_clause="AND fact.reason_code=?",
        )
        plans = {
            "namespace_all": (
                namespace_all,
                ("fixture", "", 0, 0, 10),
                ("wikidict_namespace_quarantines_source_order_idx",),
                True,
            ),
            "namespace_reason": (
                namespace_reason,
                ("fixture", "unknown_colon_prefix", "", 0, 0, 10),
                ("wikidict_namespace_quarantines_run_reason_idx",),
                True,
            ),
            "anomaly": (
                _ANOMALY_QUERY_SQL,
                ("fixture", "", 0, 0, 10),
                ("wikidict_anomaly_facts_source_order_idx",),
                True,
            ),
            "reciprocal": (
                _RECIPROCAL_QUERY_SQL,
                ("fixture", "", 0, 0, 10),
                ("wikidict_reciprocal_forward_idx",),
                True,
            ),
            "source_conflict": (
                _SOURCE_CONFLICT_QUERY_SQL,
                ("fixture", "", 0, 10),
                ("file_imports_run_file_idx", "source_rows_import_class_idx"),
                True,
            ),
            "unknown_namespace": (
                _UNKNOWN_NAMESPACE_QUERY_SQL,
                ("fixture", "", 0, 10),
                (
                    "file_imports_run_file_idx",
                    "sqlite_autoindex_wikidict_namespace_quarantines_3",
                ),
                True,
            ),
            "legacy_gate": (
                _LEGACY_GATE_QUERY_SQL,
                ("fixture", "", 0, 10),
                ("file_imports_run_file_idx",),
                True,
            ),
            "stage_namespace": (
                _STAGE_NAMESPACE_QUERY_SQL,
                ("fixture",),
                (
                    "file_imports_run_file_idx",
                    "source_rows_namespace_candidate_idx",
                ),
                True,
            ),
            "stage_anomaly": (
                _STAGE_ANOMALY_QUERY_SQL,
                ("fixture",),
                (
                    "file_imports_run_file_idx",
                    "source_rows_anomaly_candidate_idx",
                ),
                True,
            ),
            "stage_reciprocal": (
                _STAGE_RECIPROCAL_QUERY_SQL,
                ("fixture", "fixture"),
                ("file_imports_run_file_idx", "source_rows_pair_source_idx"),
                False,
            ),
        }
        connection = self.corpus.connect()
        try:
            results: Dict[str, Any] = {}
            for name, (
                query,
                parameters,
                expected_indexes,
                forbid_temp_sort,
            ) in plans.items():
                details = tuple(
                    str(row[3])
                    for row in connection.execute(
                        "EXPLAIN QUERY PLAN " + query, parameters
                    )
                )
                missing = [
                    index
                    for index in expected_indexes
                    if not any(index in detail for detail in details)
                ]
                temp_sort = any("USE TEMP B-TREE" in detail for detail in details)
                results[name] = {
                    "ok": not missing and (not forbid_temp_sort or not temp_sort),
                    "expected_indexes": list(expected_indexes),
                    "missing_indexes": missing,
                    "uses_temp_btree": temp_sort,
                    "temp_btree_forbidden": forbid_temp_sort,
                    "details": list(details),
                }
            return {
                "schema_version": "hapa.language.wikidict-qa-query-plan-audit.v1",
                "ok": all(result["ok"] for result in results.values()),
                "plans": results,
                "max_query_limit": MAX_QUERY_LIMIT,
            }
        finally:
            connection.close()

    @classmethod
    def _audit_connection(
        cls,
        connection: sqlite3.Connection,
        qa_run_id: Optional[str] = None,
        *,
        full: bool,
    ) -> Dict[str, Any]:
        """Audit one/all verified imports and require one current sealed receipt."""

        requested_import_run_id: Optional[str] = None
        if qa_run_id is not None:
            requested = connection.execute(
                "SELECT import_run_id FROM wikidict_qa_runs WHERE qa_run_id=?",
                (qa_run_id,),
            ).fetchone()
            if requested is None:
                raise WikidictQAError(
                    "qa_run_not_found", "WikiDict QA run was not found"
                )
            requested_import_run_id = str(requested[0])
        authority_rows = connection.execute(
            """
            SELECT a.import_run_id,a.dataset_id,a.import_digest,a.parser_version,
                   a.truth_boundary,r.status,r.imported_rows,r.rejected_rows
            FROM import_authorities AS a
            JOIN import_runs AS r
              ON r.import_run_id=a.import_run_id AND r.dataset_id=a.dataset_id
            WHERE r.status='verified'
            """
            + (" AND a.import_run_id=?" if requested_import_run_id else "")
            + " ORDER BY a.import_run_id",
            ((requested_import_run_id,) if requested_import_run_id else ()),
        ).fetchall()
        errors: List[str] = []
        current_qa_run_ids: List[str] = []
        missing_current: List[str] = []
        stale_count = 0
        for authority in authority_rows:
            import_run_id = str(authority["import_run_id"])
            expected_qa_run_id = cls._expected_qa_run_id(authority)
            rows = connection.execute(
                """
                SELECT qa_run_id,policy_version,prefix_registry_sha256
                FROM wikidict_qa_runs WHERE import_run_id=? ORDER BY qa_run_id
                """,
                (import_run_id,),
            ).fetchall()
            current = [
                row
                for row in rows
                if row["policy_version"] == QA_POLICY_VERSION
                and row["prefix_registry_sha256"] == PREFIX_REGISTRY_SHA256
            ]
            stale_count += len(rows) - len(current)
            if len(current) != 1 or str(current[0]["qa_run_id"]) != expected_qa_run_id:
                missing_current.append(import_run_id)
                errors.append(import_run_id + ":qa_missing_current")
                continue
            current_qa_run_ids.append(expected_qa_run_id)
            if qa_run_id is not None and qa_run_id != expected_qa_run_id:
                errors.append(import_run_id + ":qa_requested_receipt_is_stale")
            try:
                if full:
                    cls._verify_full_integrity(connection, expected_qa_run_id)
                else:
                    cls._verify_receipt_closure(connection, expected_qa_run_id)
            except WikidictQAError as exc:
                errors.append(expected_qa_run_id + ":" + exc.code)
            except sqlite3.Error:
                errors.append(expected_qa_run_id + ":qa_sqlite_integrity_failure")
            except (CorpusError, TypeError, ValueError, OverflowError):
                errors.append(expected_qa_run_id + ":qa_verifier_data_shape_failure")

        if requested_import_run_id is not None and not authority_rows:
            errors.append(requested_import_run_id + ":qa_import_not_verified")

        all_verified_ids = {
            str(row[0])
            for row in connection.execute(
                """
                SELECT a.import_run_id FROM import_authorities AS a
                JOIN import_runs AS r
                  ON r.import_run_id=a.import_run_id AND r.dataset_id=a.dataset_id
                WHERE r.status='verified'
                """
            )
        }
        for orphan in connection.execute(
            "SELECT qa_run_id,import_run_id FROM wikidict_qa_runs ORDER BY qa_run_id"
        ):
            if str(orphan["import_run_id"]) not in all_verified_ids:
                errors.append(str(orphan["qa_run_id"]) + ":qa_import_not_verified")

        placeholders = ",".join("?" for _ in current_qa_run_ids)
        fact_counts: Dict[str, int] = {}
        for table, key in (
            ("wikidict_namespace_quarantines", "namespace_facts"),
            ("wikidict_anomaly_facts", "anomaly_facts"),
            ("wikidict_reciprocal_disagreements", "reciprocal_disagreements"),
        ):
            if current_qa_run_ids:
                fact_counts[key] = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM %s WHERE qa_run_id IN (%s)"
                        % (table, placeholders),
                        tuple(current_qa_run_ids),
                    ).fetchone()[0]
                )
            else:
                fact_counts[key] = 0
        status = (
            "incomplete"
            if errors
            else (
                "not_applicable"
                if not authority_rows and qa_run_id is None
                else "complete"
            )
        )
        return {
            "schema_version": "hapa.language.wikidict-qa-integrity-audit.v2",
            "ok": not errors,
            "status": status,
            "integrity_tier": "full_source_rederivation" if full else "receipt_closure",
            "errors": errors,
            "counts": {
                "verified_imports": len(authority_rows),
                "current_qa_receipts": len(current_qa_run_ids),
                "missing_current_qa": len(missing_current),
                "stale_qa_receipts": stale_count,
                **fact_counts,
            },
            "missing_current_import_run_ids": missing_current,
            "policy_version": QA_POLICY_VERSION,
            "prefix_registry_sha256": PREFIX_REGISTRY_SHA256,
        }

    def receipt_audit(self, qa_run_id: Optional[str] = None) -> Dict[str, Any]:
        """Run the fast closed-receipt audit without rescanning all source rows."""

        if qa_run_id is not None:
            qa_run_id = _require_id(qa_run_id, "qa_run_id")
        connection = self.corpus.connect()
        try:
            connection.execute("BEGIN")
            result = self._audit_connection(connection, qa_run_id, full=False)
            connection.rollback()
            return result
        finally:
            connection.close()

    def integrity_audit(self, qa_run_id: Optional[str] = None) -> Dict[str, Any]:
        """Re-derive exact facts from source custody and compare the closed receipt."""

        if qa_run_id is not None:
            qa_run_id = _require_id(qa_run_id, "qa_run_id")
        connection = self.corpus.connect()
        try:
            connection.execute("BEGIN")
            result = self._audit_connection(connection, qa_run_id, full=True)
            connection.rollback()
            return result
        finally:
            connection.close()


def run_wikidict_namespace_qa(
    corpus: CorpusStore, import_run_id: str
) -> Dict[str, Any]:
    """Public closed entry point for the namespace-quarantine Card."""

    return WikidictNamespaceQA(corpus).run_legacy(import_run_id)


__all__ = [
    "CORRUPT_PLACEHOLDER",
    "PREFIX_REGISTRY_SHA256",
    "PREFIX_REGISTRY_VERSION",
    "QA_POLICY_VERSION",
    "WikidictNamespaceQA",
    "WikidictQAError",
    "classify_legacy_title",
    "exact_prefix_registry",
    "numeric_namespace_gate",
    "run_wikidict_namespace_qa",
]
