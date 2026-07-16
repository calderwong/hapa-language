"""Deterministic language slices over one lossless WikiDict legacy import.

The slice layer owns no source rows.  It seals one atomic read snapshot into a
shared content manifest, six (or registry-defined N) logical language views,
and bounded offline replay fixtures.  Pair artifacts are physically owned by
their target language; wordlist shards are physically owned by their source
language.  Every other relationship is a reference.

WikiDict title alignments are historical seed observations.  They are not
lexical equivalence, and unavailable target repositories are resource debt,
not evidence that an expression is absent.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
from itertools import combinations
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .corpus import CorpusStore, stable_id, wikidict_import_digest
from .events import canonical_json
from .wikidict_catalog import validate_wikidict_source_catalog
from .wikidict_qa import WikidictNamespaceQA, WikidictQAError


SLICE_REGISTRY_SCHEMA = "hapa.language.wikidict-slice-registry.v1"
SLICE_CONTENT_SCHEMA = "hapa.language.wikidict-slice-content.v1"
SLICE_RECEIPT_SCHEMA = "hapa.language.wikidict-slice-receipt.v1"
SLICE_CUSTODY_SCHEMA = "hapa.language.wikidict-slice-custody.v1"
OFFLINE_FIXTURE_SCHEMA = "hapa.language.wikidict-slice-offline-fixtures.v1"
ACQUISITION_RECEIPT_SCHEMA = "hapa.language.wikidict-acquisition.v1"
IMPORT_RECEIPT_SCHEMA = "hapa.language.wikidict-legacy-import-receipt.v1"
FILE_RECEIPT_SCHEMA = "hapa.language.wikidict-file-import-receipt.v1"
TRUTH_BOUNDARY = "interwiki_title_alignment_not_lexical_equivalence"
COVERAGE_TRUTH = "missing_artifact_is_not_lexical_absence"
AVAILABLE = "available"
TARGET_REPOSITORY_UNAVAILABLE = "target_repository_unavailable"
ARTIFACT_UNAVAILABLE_IN_PINNED_TREE = "artifact_unavailable_in_pinned_tree"
RESOURCE_DEBT = "resource_debt"

_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_OID_RE = re.compile(r"^[0-9a-f]{40}$")

PINNED_CORE_SIX_ACCEPTANCE_ORACLE = {
    "oracle_id": "oracle:wikidict:core-six:verified-real-closure-2026-07-16",
    "physical_data_file_count": 27,
    "total_byte_length": 579_179_529,
    "total_physical_rows": 18_882_228,
    "pair_file_count": 20,
    "pair_physical_rows": 7_602_720,
    "wordlist_file_count": 7,
    "wordlist_physical_rows": 11_279_508,
    "duplicate_rows": 44,
    "conflict_rows": 0,
    "maximum_raw_row_payload_bytes": 480,
    "unterminated_rows": 0,
    "owner_physical_rows": [
        {"language": "en", "physical_rows": 8_784_746},
        {"language": "it", "physical_rows": 3_333_907},
        {"language": "ja", "physical_rows": 2_545_270},
        {"language": "zh", "physical_rows": 2_529_794},
        {"language": "vi", "physical_rows": 1_242_296},
        {"language": "ko", "physical_rows": 446_215},
    ],
}


class WikidictSliceError(RuntimeError):
    """Raised when a registry or imported projection cannot be sealed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fail(code: str, message: str) -> None:
    raise WikidictSliceError(code, message)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _json_digest(value: Any) -> str:
    return _sha256(canonical_json(value).encode("utf-8"))


def _mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("registry_invalid", "%s must be an object" % field)
    return value


def _closed(value: Any, fields: Iterable[str], field: str) -> Mapping[str, Any]:
    item = _mapping(value, field)
    expected = set(fields)
    if set(item) != expected:
        _fail("registry_invalid", "%s must use the closed registry schema" % field)
    return item


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _fail("registry_invalid", "%s must be non-empty text without NUL" % field)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _fail("registry_invalid", "%s must be valid UTF-8" % field)
    return value


def _identifier(value: Any, field: str) -> str:
    result = _text(value, field)
    if _ID_RE.fullmatch(result) is None:
        _fail("registry_invalid", "%s must be a canonical identifier" % field)
    return result


def _language(value: Any, field: str) -> str:
    result = _text(value, field)
    if _LANGUAGE_RE.fullmatch(result) is None:
        _fail("registry_invalid", "%s must be a BCP-47-shaped language tag" % field)
    return result.lower()


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        _fail("registry_invalid", "%s must be a lowercase SHA-256" % field)
    return value


def _git_oid(value: Any, field: str) -> str:
    if not isinstance(value, str) or _GIT_OID_RE.fullmatch(value) is None:
        _fail("registry_invalid", "%s must be a full lowercase Git object ID" % field)
    return value


def _nullable_language(value: Any, field: str) -> Optional[str]:
    return None if value is None else _language(value, field)


def _nullable_text(value: Any, field: str) -> Optional[str]:
    return None if value is None else _text(value, field)


def _list(value: Any, field: str) -> List[Any]:
    if not isinstance(value, list):
        _fail("registry_invalid", "%s must be a list" % field)
    return value


def _nonnegative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail("registry_invalid", "%s must be a non-negative integer" % field)
    return value


def _safe_source_path(value: Any, field: str) -> str:
    result = _text(value, field)
    parts = result.split("/")
    if (
        result.startswith("/")
        or "\\" in result
        or any(part in {"", ".", ".."} for part in parts)
    ):
        _fail("registry_invalid", "%s must be a normalized relative path" % field)
    return result


def _canonical_copy(value: Any, field: str) -> Any:
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise WikidictSliceError(
            "registry_invalid", "%s must be finite canonical JSON" % field
        ) from exc


def validate_slice_registry(value: Any) -> Dict[str, Any]:
    """Validate a language-agnostic physical ownership and topology registry."""

    fields = (
        "schema_version",
        "registry_id",
        "registry_version",
        "source_registry",
        "languages",
        "repositories",
        "artifacts",
        "directions",
        "acceptance_oracle",
        "limitations",
    )
    root = _closed(value, fields, "registry")
    if root["schema_version"] != SLICE_REGISTRY_SCHEMA:
        _fail("registry_invalid", "registry schema version is unsupported")

    languages = [
        _language(raw, "languages[%d]" % index)
        for index, raw in enumerate(_list(root["languages"], "languages"))
    ]
    if len(languages) < 2 or len(set(languages)) != len(languages):
        _fail("registry_invalid", "languages must contain at least two unique tags")
    language_set = set(languages)
    language_order = {language: index for index, language in enumerate(languages)}

    source_fields = (
        "schema_version",
        "catalog_id",
        "catalog_version",
        "catalog_sha256",
        "observed_at",
        "license_identifier",
        "truth_boundary",
        "coverage_truth",
        "staleness",
    )
    raw_source = _closed(root["source_registry"], source_fields, "source_registry")
    source_registry = {
        "schema_version": _text(raw_source["schema_version"], "source_registry.schema_version"),
        "catalog_id": _identifier(raw_source["catalog_id"], "source_registry.catalog_id"),
        "catalog_version": _text(raw_source["catalog_version"], "source_registry.catalog_version"),
        "catalog_sha256": _digest(raw_source["catalog_sha256"], "source_registry.catalog_sha256"),
        "observed_at": _text(raw_source["observed_at"], "source_registry.observed_at"),
        "license_identifier": _text(raw_source["license_identifier"], "source_registry.license_identifier"),
        "truth_boundary": _text(raw_source["truth_boundary"], "source_registry.truth_boundary"),
        "coverage_truth": _text(raw_source["coverage_truth"], "source_registry.coverage_truth"),
        "staleness": _canonical_copy(raw_source["staleness"], "source_registry.staleness"),
    }
    if source_registry["truth_boundary"] != TRUTH_BOUNDARY:
        _fail("registry_invalid", "the WikiDict truth boundary may not be weakened")
    if source_registry["coverage_truth"] != COVERAGE_TRUTH:
        _fail("registry_invalid", "missing artifacts may not be treated as lexical absence")
    if source_registry["license_identifier"] != "CC0-1.0":
        _fail("registry_invalid", "WikiDict slice data must retain its CC0-1.0 identity")

    repository_fields = (
        "repository_id",
        "commit_oid",
        "tree_oid",
        "target_language",
        "license_source_path",
        "license_git_blob_oid",
        "readme_source_path",
        "readme_git_blob_oid",
        "metadata",
    )
    repositories: List[Dict[str, Any]] = []
    repository_ids = set()
    source_evidence_paths = set()
    for index, raw in enumerate(_list(root["repositories"], "repositories")):
        path = "repositories[%d]" % index
        item = _closed(raw, repository_fields, path)
        repository_id = _identifier(item["repository_id"], path + ".repository_id")
        if repository_id in repository_ids:
            _fail("registry_invalid", "repository IDs must be unique")
        repository_ids.add(repository_id)
        target_language = _nullable_language(item["target_language"], path + ".target_language")
        if target_language is not None and target_language not in language_set:
            _fail("registry_invalid", "repository target language is outside the registry")
        license_path = _safe_source_path(item["license_source_path"], path + ".license_source_path")
        readme_path = _safe_source_path(item["readme_source_path"], path + ".readme_source_path")
        if not license_path.startswith(repository_id + "/") or not readme_path.startswith(
            repository_id + "/"
        ):
            _fail("registry_invalid", "source evidence must remain inside its repository")
        if license_path == readme_path or license_path in source_evidence_paths or readme_path in source_evidence_paths:
            _fail("registry_invalid", "source evidence paths must be unique")
        source_evidence_paths.update((license_path, readme_path))
        repositories.append(
            {
                "repository_id": repository_id,
                "commit_oid": _git_oid(item["commit_oid"], path + ".commit_oid"),
                "tree_oid": _git_oid(item["tree_oid"], path + ".tree_oid"),
                "target_language": target_language,
                "license_source_path": license_path,
                "license_git_blob_oid": _git_oid(
                    item["license_git_blob_oid"], path + ".license_git_blob_oid"
                ),
                "readme_source_path": readme_path,
                "readme_git_blob_oid": _git_oid(
                    item["readme_git_blob_oid"], path + ".readme_git_blob_oid"
                ),
                "metadata": _canonical_copy(item["metadata"], path + ".metadata"),
            }
        )
    if not repositories:
        _fail("registry_invalid", "at least one repository is required")
    repository_targets = {
        row["repository_id"]: row["target_language"] for row in repositories
    }
    available_target_repositories = {
        language for language in repository_targets.values() if language is not None
    }

    artifact_fields = (
        "artifact_id",
        "repository_id",
        "source_path",
        "expected_git_blob_oid",
        "artifact_kind",
        "row_format",
        "source_language",
        "target_language",
        "language",
        "segment",
        "semantic_status",
        "owner_language",
    )
    artifacts: List[Dict[str, Any]] = []
    artifact_by_id: Dict[str, Dict[str, Any]] = {}
    artifact_paths = set()
    wordlists_by_language: Dict[str, List[str]] = {language: [] for language in languages}
    pair_by_direction: Dict[Tuple[str, str], str] = {}
    for index, raw in enumerate(_list(root["artifacts"], "artifacts")):
        path = "artifacts[%d]" % index
        item = _closed(raw, artifact_fields, path)
        artifact_id = _identifier(item["artifact_id"], path + ".artifact_id")
        repository_id = _identifier(item["repository_id"], path + ".repository_id")
        source_path = _safe_source_path(item["source_path"], path + ".source_path")
        if repository_id not in repository_ids or not source_path.startswith(repository_id + "/"):
            _fail("registry_invalid", "artifact repository lineage is invalid")
        if artifact_id in artifact_by_id or source_path in artifact_paths:
            _fail("registry_invalid", "artifact IDs and paths must be unique")
        artifact_paths.add(source_path)
        kind = _text(item["artifact_kind"], path + ".artifact_kind")
        row_format = _text(item["row_format"], path + ".row_format")
        source_language = _nullable_language(item["source_language"], path + ".source_language")
        target_language = _nullable_language(item["target_language"], path + ".target_language")
        language = _nullable_language(item["language"], path + ".language")
        segment = _nullable_text(item["segment"], path + ".segment")
        semantic_status = _text(item["semantic_status"], path + ".semantic_status")
        owner_language = _language(item["owner_language"], path + ".owner_language")
        if owner_language not in language_set:
            _fail("registry_invalid", "artifact owner is outside the registry")
        if kind == "directed_title_alignment":
            if (
                row_format != "pair_tsv"
                or source_language not in language_set
                or target_language not in language_set
                or source_language == target_language
                or language is not None
                or segment is not None
                or semantic_status != "interwiki_title_alignment_only"
                or owner_language != target_language
                or repository_targets[repository_id] != target_language
            ):
                _fail("registry_invalid", "pair artifacts must be owned by their target language")
            pair = (str(source_language), str(target_language))
            if pair in pair_by_direction:
                _fail("registry_invalid", "a direction may have only one physical pair artifact")
            pair_by_direction[pair] = artifact_id
        elif kind == "monolingual_title_wordlist":
            if (
                row_format != "wordlist"
                or source_language is not None
                or target_language is not None
                or language not in language_set
                or semantic_status != "monolingual_title_membership_only"
                or owner_language != language
                or repository_targets[repository_id] not in (None, language)
            ):
                _fail("registry_invalid", "wordlists must be owned by their language")
            wordlists_by_language[str(language)].append(artifact_id)
        else:
            _fail("registry_invalid", "artifact kind is unsupported")
        record = {
            "artifact_id": artifact_id,
            "repository_id": repository_id,
            "source_path": source_path,
            "expected_git_blob_oid": _git_oid(
                item["expected_git_blob_oid"], path + ".expected_git_blob_oid"
            ),
            "artifact_kind": kind,
            "row_format": row_format,
            "source_language": source_language,
            "target_language": target_language,
            "language": language,
            "segment": segment,
            "semantic_status": semantic_status,
            "owner_language": owner_language,
        }
        artifacts.append(record)
        artifact_by_id[artifact_id] = record
    if not artifacts or any(not wordlists_by_language[language] for language in languages):
        _fail("registry_invalid", "every registry language needs at least one wordlist shard")

    direction_fields = (
        "source_language",
        "target_language",
        "availability_status",
        "artifact_id",
        "debt_code",
    )
    directions: List[Dict[str, Any]] = []
    direction_by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for index, raw in enumerate(_list(root["directions"], "directions")):
        path = "directions[%d]" % index
        item = _closed(raw, direction_fields, path)
        source = _language(item["source_language"], path + ".source_language")
        target = _language(item["target_language"], path + ".target_language")
        pair = (source, target)
        if source not in language_set or target not in language_set or source == target:
            _fail("registry_invalid", "direction endpoints are invalid")
        if pair in direction_by_pair:
            _fail("registry_invalid", "directions must be unique")
        status = _text(item["availability_status"], path + ".availability_status")
        artifact_id = item["artifact_id"]
        debt_code = item["debt_code"]
        if status == AVAILABLE:
            artifact_id = _identifier(artifact_id, path + ".artifact_id")
            if debt_code is not None or pair_by_direction.get(pair) != artifact_id:
                _fail("registry_invalid", "available directions must bind their exact pair artifact")
        elif status == TARGET_REPOSITORY_UNAVAILABLE:
            if (
                artifact_id is not None
                or debt_code != TARGET_REPOSITORY_UNAVAILABLE
                or pair in pair_by_direction
                or target in available_target_repositories
            ):
                _fail("registry_invalid", "unavailable directions must remain typed resource debt")
        elif status == ARTIFACT_UNAVAILABLE_IN_PINNED_TREE:
            if (
                artifact_id is not None
                or debt_code != ARTIFACT_UNAVAILABLE_IN_PINNED_TREE
                or pair in pair_by_direction
                or target not in available_target_repositories
            ):
                _fail(
                    "registry_invalid",
                    "partial-tree directions must remain typed resource debt",
                )
        else:
            _fail("registry_invalid", "direction availability status is unsupported")
        record = {
            "source_language": source,
            "target_language": target,
            "availability_status": status,
            "artifact_id": artifact_id,
            "debt_code": debt_code,
        }
        directions.append(record)
        direction_by_pair[pair] = record

    expected_pairs = {
        (source, target)
        for source in languages
        for target in languages
        if source != target
    }
    if set(direction_by_pair) != expected_pairs or set(pair_by_direction) != {
        pair for pair, row in direction_by_pair.items() if row["availability_status"] == AVAILABLE
    }:
        _fail("registry_invalid", "directions must close the complete ordered topology")

    oracle_fields = (
        "oracle_id",
        "physical_data_file_count",
        "total_byte_length",
        "total_physical_rows",
        "pair_file_count",
        "pair_physical_rows",
        "wordlist_file_count",
        "wordlist_physical_rows",
        "duplicate_rows",
        "conflict_rows",
        "maximum_raw_row_payload_bytes",
        "unterminated_rows",
        "owner_physical_rows",
    )
    raw_oracle = _closed(root["acceptance_oracle"], oracle_fields, "acceptance_oracle")
    owner_rows: List[Dict[str, Any]] = []
    owner_seen = set()
    for index, raw in enumerate(
        _list(raw_oracle["owner_physical_rows"], "acceptance_oracle.owner_physical_rows")
    ):
        path = "acceptance_oracle.owner_physical_rows[%d]" % index
        item = _closed(raw, ("language", "physical_rows"), path)
        language = _language(item["language"], path + ".language")
        if language not in language_set or language in owner_seen:
            _fail("registry_invalid", "acceptance owner rows must close registry languages")
        owner_seen.add(language)
        owner_rows.append(
            {
                "language": language,
                "physical_rows": _nonnegative_int(
                    item["physical_rows"], path + ".physical_rows"
                ),
            }
        )
    if owner_seen != language_set:
        _fail("registry_invalid", "acceptance owner rows must include every language")
    owner_rows.sort(key=lambda row: language_order[row["language"]])
    acceptance_oracle = {
        "oracle_id": _identifier(raw_oracle["oracle_id"], "acceptance_oracle.oracle_id"),
        "physical_data_file_count": _nonnegative_int(
            raw_oracle["physical_data_file_count"],
            "acceptance_oracle.physical_data_file_count",
        ),
        "total_byte_length": _nonnegative_int(
            raw_oracle["total_byte_length"], "acceptance_oracle.total_byte_length"
        ),
        "total_physical_rows": _nonnegative_int(
            raw_oracle["total_physical_rows"], "acceptance_oracle.total_physical_rows"
        ),
        "pair_file_count": _nonnegative_int(
            raw_oracle["pair_file_count"], "acceptance_oracle.pair_file_count"
        ),
        "pair_physical_rows": _nonnegative_int(
            raw_oracle["pair_physical_rows"], "acceptance_oracle.pair_physical_rows"
        ),
        "wordlist_file_count": _nonnegative_int(
            raw_oracle["wordlist_file_count"], "acceptance_oracle.wordlist_file_count"
        ),
        "wordlist_physical_rows": _nonnegative_int(
            raw_oracle["wordlist_physical_rows"],
            "acceptance_oracle.wordlist_physical_rows",
        ),
        "duplicate_rows": _nonnegative_int(
            raw_oracle["duplicate_rows"], "acceptance_oracle.duplicate_rows"
        ),
        "conflict_rows": _nonnegative_int(
            raw_oracle["conflict_rows"], "acceptance_oracle.conflict_rows"
        ),
        "maximum_raw_row_payload_bytes": _nonnegative_int(
            raw_oracle["maximum_raw_row_payload_bytes"],
            "acceptance_oracle.maximum_raw_row_payload_bytes",
        ),
        "unterminated_rows": _nonnegative_int(
            raw_oracle["unterminated_rows"], "acceptance_oracle.unterminated_rows"
        ),
        "owner_physical_rows": owner_rows,
    }
    pair_count = sum(row["row_format"] == "pair_tsv" for row in artifacts)
    wordlist_count = len(artifacts) - pair_count
    if (
        acceptance_oracle["physical_data_file_count"] != len(artifacts)
        or acceptance_oracle["pair_file_count"] != pair_count
        or acceptance_oracle["wordlist_file_count"] != wordlist_count
        or acceptance_oracle["pair_physical_rows"]
        + acceptance_oracle["wordlist_physical_rows"]
        != acceptance_oracle["total_physical_rows"]
        or sum(row["physical_rows"] for row in owner_rows)
        != acceptance_oracle["total_physical_rows"]
        or acceptance_oracle["duplicate_rows"]
        + acceptance_oracle["conflict_rows"]
        > acceptance_oracle["total_physical_rows"]
        or acceptance_oracle["unterminated_rows"]
        > acceptance_oracle["total_physical_rows"]
    ):
        _fail("registry_invalid", "acceptance oracle is internally inconsistent")

    limitations = [
        _text(raw, "limitations[%d]" % index)
        for index, raw in enumerate(_list(root["limitations"], "limitations"))
    ]
    if not limitations or len(set(limitations)) != len(limitations):
        _fail("registry_invalid", "limitations must be non-empty and unique")

    repositories.sort(key=lambda row: row["repository_id"])
    artifacts.sort(key=lambda row: (row["source_path"], row["artifact_id"]))
    directions.sort(
        key=lambda row: (
            language_order[row["source_language"]],
            language_order[row["target_language"]],
        )
    )
    normalized = {
        "schema_version": SLICE_REGISTRY_SCHEMA,
        "registry_id": _identifier(root["registry_id"], "registry_id"),
        "registry_version": _text(root["registry_version"], "registry_version"),
        "source_registry": source_registry,
        "languages": languages,
        "repositories": repositories,
        "artifacts": artifacts,
        "directions": directions,
        "acceptance_oracle": acceptance_oracle,
        "limitations": limitations,
    }
    # Prove the normalized object itself is canonical-JSON safe.
    canonical_json(normalized)
    return normalized


def registry_from_catalog(value: Any) -> Dict[str, Any]:
    """Translate the closed pinned source catalog into the generic slice registry."""

    catalog = validate_wikidict_source_catalog(copy.deepcopy(value))
    languages = list(catalog["generated_from"]["core_languages"])
    repositories = []
    for repository in catalog["repositories"]:
        repository_id = repository["repository_id"]
        repositories.append(
            {
                "repository_id": repository_id,
                "commit_oid": repository["commit_oid"],
                "tree_oid": repository["tree_oid"],
                "target_language": repository["target_language"],
                "license_source_path": repository_id + "/" + repository["license"]["path"],
                "license_git_blob_oid": repository["license"]["git_blob_oid"],
                "readme_source_path": repository_id + "/" + repository["readme"]["path"],
                "readme_git_blob_oid": repository["readme"]["git_blob_oid"],
                "metadata": {
                    "url": repository["url"],
                    "role": repository["role"],
                    "upstream_url": repository["upstream_url"],
                    "commit_timestamp": repository["commit_timestamp"],
                    "freshness_status": repository["freshness_status"],
                },
            }
        )
    artifacts = []
    for artifact in catalog["artifacts"]:
        is_pair = artifact["artifact_kind"] == "directed_title_alignment"
        owner = artifact["target_language"] if is_pair else artifact["language"]
        artifacts.append(
            {
                "artifact_id": artifact["artifact_id"],
                "repository_id": artifact["repository_id"],
                "source_path": artifact["repository_id"] + "/" + artifact["git_path"],
                "expected_git_blob_oid": artifact["git_blob_oid"],
                "artifact_kind": artifact["artifact_kind"],
                "row_format": "pair_tsv" if is_pair else "wordlist",
                "source_language": artifact["source_language"],
                "target_language": artifact["target_language"],
                "language": artifact["language"],
                "segment": artifact["segment"],
                "semantic_status": artifact["semantic_status"],
                "owner_language": owner,
            }
        )
    directions = [
        {
            "source_language": row["source_language"],
            "target_language": row["target_language"],
            "availability_status": row["status"],
            "artifact_id": row["artifact_id"],
            "debt_code": (
                TARGET_REPOSITORY_UNAVAILABLE
                if row["status"] == TARGET_REPOSITORY_UNAVAILABLE
                else None
            ),
        }
        for row in catalog["coverage"]["directions"]
    ]
    registry = {
        "schema_version": SLICE_REGISTRY_SCHEMA,
        "registry_id": "registry:wikidict-slices:" + catalog["catalog_id"],
        "registry_version": catalog["version"],
        "source_registry": {
            "schema_version": catalog["schema_version"],
            "catalog_id": catalog["catalog_id"],
            "catalog_version": catalog["version"],
            "catalog_sha256": _json_digest(catalog),
            "observed_at": catalog["generated_from"]["observed_at"],
            "license_identifier": catalog["license_policy"]["spdx_id"],
            "truth_boundary": catalog["generated_from"]["truth_boundary"],
            "coverage_truth": catalog["coverage"]["coverage_truth"],
            "staleness": catalog["staleness"],
        },
        "languages": languages,
        "repositories": repositories,
        "artifacts": artifacts,
        "directions": directions,
        "acceptance_oracle": copy.deepcopy(PINNED_CORE_SIX_ACCEPTANCE_ORACLE),
        "limitations": [
            "legacy title alignments are not lexical equivalence",
            "missing target repositories are resource debt, not lexical absence",
            "legacy rows have no numeric namespace and remain discovery-ineligible",
            "script, variety, lemma, morphology, tokenization, and sense are not inferred",
            "historical snapshots are bootstrap and regression evidence only",
        ],
    }
    return validate_slice_registry(registry)


def _sum_fields(rows: Sequence[Mapping[str, Any]], fields: Sequence[str]) -> Dict[str, int]:
    return {field: sum(int(row[field]) for row in rows) for field in fields}


_QA_SUM_FIELDS = (
    "physical_rows",
    "observation_rows",
    "duplicate_rows",
    "conflict_rows",
    "parser_anomaly_rows",
    "parser_semantic_quarantine_rows",
    "namespace_fact_count",
    "namespace_quarantined_rows",
    "known_non_main_namespace_rows",
    "unknown_colon_prefix_rows",
    "unknown_namespace_rows",
    "anomaly_fact_count",
    "anomaly_rows",
    "anomaly_occurrences",
    "reciprocal_disagreement_memberships",
    "reciprocal_member_rows",
    "qa_quarantined_rows",
    "classified_namespace_zero_rows",
    "discovery_eligible_rows",
    "gap_job_eligible_rows",
    "card_job_eligible_rows",
)


class WikidictSliceProjector:
    """Seal a shared logical projection from one current QA-closed import."""

    def __init__(self, corpus: CorpusStore, registry: Mapping[str, Any]) -> None:
        if not isinstance(corpus, CorpusStore):
            _fail("invalid_corpus", "slice projection requires a CorpusStore")
        self.corpus = corpus
        self.registry = validate_slice_registry(copy.deepcopy(registry))
        self.registry_digest = _json_digest(self.registry)

    @staticmethod
    def _load_authority(
        connection: sqlite3.Connection, import_run_id: str, qa_run_id: str
    ) -> Tuple[sqlite3.Row, Dict[str, Any], sqlite3.Row]:
        row = connection.execute(
            """
            SELECT a.*,r.receipt_sha256 AS import_receipt_sha256,
                   r.status AS import_status,r.imported_rows,r.rejected_rows,
                   r.receipt_json AS import_receipt_json,
                   d.snapshot_id AS dataset_snapshot_id,d.catalog_id,
                   d.source_kind,d.source_revision AS dataset_source_revision,
                   d.artifact_manifest_sha256,d.license_identifier AS dataset_license,
                   d.acquisition_status,d.extensions_json
            FROM import_authorities AS a
            JOIN import_runs AS r
              ON r.import_run_id=a.import_run_id AND r.dataset_id=a.dataset_id
            JOIN datasets AS d ON d.dataset_id=a.dataset_id
            WHERE a.import_run_id=?
            """,
            (import_run_id,),
        ).fetchone()
        if row is None or str(row["import_status"]) != "verified":
            _fail("import_authority_unavailable", "terminal verified import authority is unavailable")
        qa = connection.execute(
            "SELECT * FROM wikidict_qa_runs WHERE qa_run_id=? AND import_run_id=?",
            (qa_run_id, import_run_id),
        ).fetchone()
        if qa is None:
            _fail("qa_authority_unavailable", "the requested QA receipt does not own this import")
        raw_json = str(row["import_receipt_json"])
        try:
            receipt = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise WikidictSliceError("import_receipt_invalid", "terminal import receipt is invalid JSON") from exc
        acquisition = receipt.get("acquisition")
        if (
            canonical_json(receipt) != raw_json
            or _sha256(raw_json.encode("utf-8")) != str(row["import_receipt_sha256"])
            or receipt.get("schema_version") != IMPORT_RECEIPT_SCHEMA
            or receipt.get("import_digest") != wikidict_import_digest(receipt)
            or receipt.get("import_digest") != row["import_digest"]
            or receipt.get("import_run_id") != row["import_run_id"]
            or receipt.get("dataset_id") != row["dataset_id"]
            or receipt.get("parser_version") != row["parser_version"]
            or receipt.get("truth_boundary") != TRUTH_BOUNDARY
            or not isinstance(acquisition, Mapping)
            or acquisition.get("job_id") != row["acquisition_job_id"]
            or acquisition.get("receipt_sha256") != row["acquisition_receipt_sha256"]
            or acquisition.get("snapshot_id") != row["snapshot_id"]
            or acquisition.get("snapshot_manifest_sha256") != row["snapshot_manifest_sha256"]
            or acquisition.get("source_manifest_sha256") != row["source_manifest_sha256"]
            or row["dataset_snapshot_id"] != row["snapshot_id"]
            or row["artifact_manifest_sha256"] != row["snapshot_manifest_sha256"]
            or row["acquisition_status"] != "verified"
            or row["dataset_license"] != "CC0-1.0"
            or row["source_kind"] != "wikidict_legacy_interwiki_seed"
            or receipt.get("license_identifier") != "CC0-1.0"
            or receipt.get("namespace_status") != "unknown_namespace"
            or receipt.get("lineage_policy")
            != {
                "raw_rows_lossless": True,
                "direction_preserved": True,
                "normalization_replaces_identity": False,
                "namespace_zero_asserted": False,
                "edges_created": False,
                "lexical_equivalence_asserted": False,
            }
        ):
            _fail("import_receipt_mismatch", "terminal import receipt does not reconstruct")
        return row, receipt, qa

    def _verify_acquisition_receipt(
        self, authority: sqlite3.Row, value: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Bind commit/tree and logical inventory to the exact custody receipt."""

        if not isinstance(value, Mapping):
            _fail(
                "acquisition_receipt_required",
                "the exact verified acquisition receipt is required",
            )
        receipt = _canonical_copy(value, "acquisition_receipt")
        receipt_basis = {
            key: item for key, item in receipt.items() if key != "receipt_digest"
        }
        snapshot = receipt.get("snapshot")
        if (
            receipt.get("schema_version") != ACQUISITION_RECEIPT_SCHEMA
            or receipt.get("status") != "verified"
            or receipt.get("receipt_digest") != _json_digest(receipt_basis)
            or receipt.get("receipt_digest")
            != authority["acquisition_receipt_sha256"]
            or receipt.get("job_id") != authority["acquisition_job_id"]
            or receipt.get("source_manifest_digest")
            != authority["source_manifest_sha256"]
            or not isinstance(snapshot, Mapping)
            or snapshot.get("snapshot_id") != authority["snapshot_id"]
            or snapshot.get("manifest_digest")
            != authority["snapshot_manifest_sha256"]
            or snapshot.get("source_manifest_digest")
            != authority["source_manifest_sha256"]
            or snapshot.get("truth_boundary") != TRUTH_BOUNDARY
            or snapshot.get("languages") != self.registry["languages"]
        ):
            _fail(
                "acquisition_receipt_mismatch",
                "acquisition receipt does not match terminal import custody",
            )

        repository_rows = snapshot.get("repositories")
        if not isinstance(repository_rows, list):
            _fail(
                "acquisition_repository_mismatch",
                "acquisition snapshot repository closure is unavailable",
            )
        actual_repositories: Dict[str, Dict[str, str]] = {}
        for raw in repository_rows:
            if not isinstance(raw, Mapping) or set(raw) != {
                "repository_id",
                "commit_oid",
                "tree_oid",
            }:
                _fail(
                    "acquisition_repository_mismatch",
                    "acquisition repository rows must be exact",
                )
            repository_id = raw.get("repository_id")
            if not isinstance(repository_id, str) or repository_id in actual_repositories:
                _fail(
                    "acquisition_repository_mismatch",
                    "acquisition repository identities must be unique",
                )
            actual_repositories[repository_id] = {
                "repository_id": repository_id,
                "commit_oid": raw.get("commit_oid"),
                "tree_oid": raw.get("tree_oid"),
            }
        expected_repositories = {
            row["repository_id"]: {
                "repository_id": row["repository_id"],
                "commit_oid": row["commit_oid"],
                "tree_oid": row["tree_oid"],
            }
            for row in self.registry["repositories"]
        }
        if actual_repositories != expected_repositories:
            _fail(
                "acquisition_repository_mismatch",
                "registry commit/tree evidence differs from acquisition snapshot",
            )

        inventory_rows = snapshot.get("inventory")
        if not isinstance(inventory_rows, list):
            _fail(
                "acquisition_inventory_mismatch",
                "acquisition snapshot inventory is unavailable",
            )
        actual_inventory: Dict[str, Dict[str, str]] = {}
        for raw in inventory_rows:
            if not isinstance(raw, Mapping):
                _fail(
                    "acquisition_inventory_mismatch",
                    "acquisition inventory rows must be objects",
                )
            source_path = raw.get("source_path")
            role = raw.get("role")
            git_blob_oid = raw.get("git_blob_oid")
            if (
                not isinstance(source_path, str)
                or source_path in actual_inventory
                or role not in {"data", "license", "readme"}
                or not isinstance(git_blob_oid, str)
            ):
                _fail(
                    "acquisition_inventory_mismatch",
                    "acquisition inventory identity is invalid",
                )
            actual_inventory[source_path] = {
                "source_path": source_path,
                "role": role,
                "git_blob_oid": git_blob_oid,
            }
        expected_inventory: Dict[str, Dict[str, str]] = {}
        for artifact in self.registry["artifacts"]:
            expected_inventory[artifact["source_path"]] = {
                "source_path": artifact["source_path"],
                "role": "data",
                "git_blob_oid": artifact["expected_git_blob_oid"],
            }
        for repository in self.registry["repositories"]:
            expected_inventory[repository["license_source_path"]] = {
                "source_path": repository["license_source_path"],
                "role": "license",
                "git_blob_oid": repository["license_git_blob_oid"],
            }
            expected_inventory[repository["readme_source_path"]] = {
                "source_path": repository["readme_source_path"],
                "role": "readme",
                "git_blob_oid": repository["readme_git_blob_oid"],
            }
        if (
            actual_inventory != expected_inventory
            or snapshot.get("logical_artifact_count") != len(expected_inventory)
        ):
            _fail(
                "acquisition_inventory_mismatch",
                "registry artifacts differ from acquisition snapshot inventory",
            )
        stable = {
            "source_id": receipt.get("source_id"),
            "scope": receipt.get("scope"),
            "snapshot_repository_sha256": _json_digest(
                [actual_repositories[key] for key in sorted(actual_repositories)]
            ),
            "snapshot_inventory_sha256": _json_digest(
                [actual_inventory[key] for key in sorted(actual_inventory)]
            ),
        }
        return {
            "stable": stable,
            "custody": {
                "schema_version": receipt.get("schema_version"),
                "job_id": receipt.get("job_id"),
                "receipt_sha256": receipt.get("receipt_digest"),
                "started_at": receipt.get("started_at"),
                "acquired_at": receipt.get("acquired_at"),
                "timestamp_authority": "exact_verified_acquisition_receipt",
            },
        }

    @staticmethod
    def _inventory_receipt(row: Mapping[str, Any]) -> Dict[str, Any]:
        kind = str(row["artifact_kind"])
        role = "license" if kind == "source_license" else "readme" if kind == "source_readme" else "data"
        return {
            "file_id": row["file_id"],
            "source_path": row["source_path"],
            "role": role,
            "artifact_id": row["artifact_id"],
            "artifact_kind": row["artifact_kind"],
            "artifact_sha256": row["artifact_sha256"],
            "git_blob_oid": row["git_blob_oid"],
            "byte_length": row["byte_length"],
            "row_count": row["row_count"],
            "source_revision": row["source_revision"],
            "license_identifier": row["license_identifier"],
            "source_language": row["source_language"],
            "target_language": row["target_language"],
        }

    @staticmethod
    def _file_receipt(row: Mapping[str, Any]) -> Dict[str, Any]:
        raw = str(row["receipt_json"])
        try:
            receipt = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise WikidictSliceError("file_receipt_invalid", "file receipt is invalid JSON") from exc
        basis = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
        expected_digest = _json_digest(basis)
        compared = (
            "file_import_id",
            "file_id",
            "artifact_sha256",
            "source_path",
            "artifact_id",
            "git_blob_oid",
            "source_revision",
            "license_identifier",
            "semantic_status",
            "namespace_status",
            "byte_length",
            "row_format",
            "source_language",
            "target_language",
            "row_count",
            "observation_rows",
            "duplicate_rows",
            "conflict_rows",
            "anomaly_rows",
            "semantic_quarantine_rows",
            "row_stream_sha256",
            "classification_sha256",
        )
        if (
            canonical_json(receipt) != raw
            or receipt.get("schema_version") != FILE_RECEIPT_SCHEMA
            or receipt.get("receipt_sha256") != expected_digest
            or row["receipt_sha256"] != expected_digest
            or any(receipt.get(field) != row[field] for field in compared)
        ):
            _fail("file_receipt_mismatch", "file import receipt does not reconstruct")
        return receipt

    def _load_files(
        self, connection: sqlite3.Connection, authority: sqlite3.Row, import_receipt: Mapping[str, Any]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, sqlite3.Row], List[Dict[str, Any]]]:
        inventory_rows = connection.execute(
            "SELECT * FROM dataset_files WHERE dataset_id=? ORDER BY source_path",
            (authority["dataset_id"],),
        ).fetchall()
        expected_inventory_paths = {
            row["source_path"] for row in self.registry["artifacts"]
        }
        for repository in self.registry["repositories"]:
            expected_inventory_paths.add(repository["license_source_path"])
            expected_inventory_paths.add(repository["readme_source_path"])
        if {str(row["source_path"]) for row in inventory_rows} != expected_inventory_paths:
            _fail(
                "inventory_receipt_mismatch",
                "dataset inventory differs from registry and acquisition closure",
            )
        inventory_receipts = [self._inventory_receipt(row) for row in inventory_rows]
        if import_receipt.get("inventory") != inventory_receipts:
            _fail("inventory_receipt_mismatch", "dataset inventory differs from terminal receipt")

        imports = connection.execute(
            "SELECT * FROM file_imports WHERE import_run_id=? ORDER BY source_path",
            (authority["import_run_id"],),
        ).fetchall()
        parsed_receipts = [self._file_receipt(row) for row in imports]
        if import_receipt.get("files") != parsed_receipts:
            _fail("file_closure_mismatch", "file imports differ from terminal receipt")
        inventory_by_file_id = {
            str(row["file_id"]): row for row in inventory_rows
        }

        registry_repositories = {
            row["repository_id"]: row for row in self.registry["repositories"]
        }
        registry_artifacts = {row["artifact_id"]: row for row in self.registry["artifacts"]}
        if {str(row["artifact_id"]) for row in imports} != set(registry_artifacts):
            _fail("registry_artifact_closure_mismatch", "imported data does not close the slice registry")
        imports_by_artifact: Dict[str, sqlite3.Row] = {}
        for row in imports:
            artifact_id = str(row["artifact_id"])
            expected = registry_artifacts[artifact_id]
            expected_repository = registry_repositories[expected["repository_id"]]
            inventory_row = inventory_by_file_id.get(str(row["file_id"]))
            expected_source = expected["source_language"] if expected["row_format"] == "pair_tsv" else expected["language"]
            if (
                inventory_row is None
                or inventory_row["artifact_id"] != row["artifact_id"]
                or inventory_row["artifact_kind"] != expected["artifact_kind"]
                or inventory_row["artifact_sha256"] != row["artifact_sha256"]
                or inventory_row["source_path"] != row["source_path"]
                or inventory_row["git_blob_oid"] != row["git_blob_oid"]
                or inventory_row["source_revision"] != row["source_revision"]
                or inventory_row["license_identifier"] != row["license_identifier"]
                or inventory_row["byte_length"] != row["byte_length"]
                or inventory_row["row_count"] != row["row_count"]
                or inventory_row["source_language"] != row["source_language"]
                or inventory_row["target_language"] != row["target_language"]
                or inventory_row["dataset_id"] != row["dataset_id"]
                or row["source_path"] != expected["source_path"]
                or row["git_blob_oid"] != expected["expected_git_blob_oid"]
                or row["source_revision"] != expected_repository["commit_oid"]
                or row["row_format"] != expected["row_format"]
                or row["source_language"] != expected_source
                or row["target_language"] != expected["target_language"]
                or row["semantic_status"] != expected["semantic_status"]
                or row["license_identifier"] != "CC0-1.0"
                or row["dataset_id"] != authority["dataset_id"]
                or row["snapshot_id"] != authority["snapshot_id"]
                or row["parser_version"] != authority["parser_version"]
            ):
                _fail("registry_artifact_mismatch", "imported artifact differs from registry authority")
            imports_by_artifact[artifact_id] = row

        expected_evidence: Dict[str, Tuple[str, str, str]] = {}
        for repository in self.registry["repositories"]:
            expected_evidence[repository["license_source_path"]] = (
                "source_license",
                repository["license_git_blob_oid"],
                repository["commit_oid"],
            )
            expected_evidence[repository["readme_source_path"]] = (
                "source_readme",
                repository["readme_git_blob_oid"],
                repository["commit_oid"],
            )
        evidence_rows = [row for row in inventory_rows if str(row["artifact_kind"]).startswith("source_")]
        if {str(row["source_path"]) for row in evidence_rows} != set(expected_evidence):
            _fail("source_evidence_closure_mismatch", "LICENSE/README evidence closure mismatches")
        source_evidence = []
        for row in evidence_rows:
            expected_kind, expected_oid, expected_revision = expected_evidence[
                str(row["source_path"])
            ]
            if (
                row["artifact_kind"] != expected_kind
                or row["git_blob_oid"] != expected_oid
                or row["source_revision"] != expected_revision
            ):
                _fail("source_evidence_mismatch", "LICENSE/README evidence differs from registry")
            source_evidence.append(
                {
                    "file_id": row["file_id"],
                    "source_path": row["source_path"],
                    "artifact_kind": row["artifact_kind"],
                    "artifact_sha256": row["artifact_sha256"],
                    "git_blob_oid": row["git_blob_oid"],
                    "source_revision": row["source_revision"],
                    "byte_length": int(row["byte_length"]),
                    "license_identifier": row["license_identifier"],
                }
            )
        source_evidence.sort(key=lambda row: row["source_path"])
        return inventory_receipts, parsed_receipts, imports_by_artifact, source_evidence

    @staticmethod
    def _qa_maps(connection: sqlite3.Connection, qa_run_id: str) -> Dict[str, Dict[str, int]]:
        result: Dict[str, Dict[str, int]] = {}

        def bucket(file_import_id: str) -> Dict[str, int]:
            return result.setdefault(
                file_import_id,
                {
                    "namespace_fact_count": 0,
                    "namespace_quarantined_rows": 0,
                    "known_non_main_namespace_rows": 0,
                    "unknown_colon_prefix_rows": 0,
                    "anomaly_fact_count": 0,
                    "anomaly_rows": 0,
                    "anomaly_occurrences": 0,
                    "reciprocal_disagreement_memberships": 0,
                    "reciprocal_member_rows": 0,
                    "qa_quarantined_rows": 0,
                },
            )

        for row in connection.execute(
            """
            SELECT file_import_id,COUNT(*) AS fact_count,
                   COUNT(DISTINCT source_row_id) AS row_count,
                   COUNT(DISTINCT CASE WHEN reason_code='known_non_main_namespace_prefix' THEN source_row_id END) AS known_rows,
                   COUNT(DISTINCT CASE WHEN reason_code='unknown_colon_prefix' THEN source_row_id END) AS unknown_colon_rows
            FROM wikidict_namespace_quarantines
            WHERE qa_run_id=? GROUP BY file_import_id
            """,
            (qa_run_id,),
        ):
            item = bucket(str(row["file_import_id"]))
            item.update(
                namespace_fact_count=int(row["fact_count"]),
                namespace_quarantined_rows=int(row["row_count"]),
                known_non_main_namespace_rows=int(row["known_rows"]),
                unknown_colon_prefix_rows=int(row["unknown_colon_rows"]),
            )
        for row in connection.execute(
            """
            SELECT file_import_id,COUNT(*) AS fact_count,
                   COUNT(DISTINCT source_row_id) AS row_count,
                   SUM(occurrence_count) AS occurrences
            FROM wikidict_anomaly_facts
            WHERE qa_run_id=? GROUP BY file_import_id
            """,
            (qa_run_id,),
        ):
            item = bucket(str(row["file_import_id"]))
            item.update(
                anomaly_fact_count=int(row["fact_count"]),
                anomaly_rows=int(row["row_count"]),
                anomaly_occurrences=int(row["occurrences"]),
            )
        for row in connection.execute(
            """
            WITH members AS (
                SELECT reciprocal_disagreement_id AS fact_id,
                       forward_file_import_id AS file_import_id,
                       forward_source_row_id AS source_row_id
                FROM wikidict_reciprocal_disagreements WHERE qa_run_id=?
                UNION
                SELECT reciprocal_disagreement_id,reverse_file_import_id,reverse_source_row_id
                FROM wikidict_reciprocal_disagreements WHERE qa_run_id=?
            )
            SELECT file_import_id,COUNT(DISTINCT fact_id) AS facts,
                   COUNT(DISTINCT source_row_id) AS rows
            FROM members GROUP BY file_import_id
            """,
            (qa_run_id, qa_run_id),
        ):
            item = bucket(str(row["file_import_id"]))
            item.update(
                reciprocal_disagreement_memberships=int(row["facts"]),
                reciprocal_member_rows=int(row["rows"]),
            )
        for row in connection.execute(
            """
            WITH quarantined AS (
                SELECT source_row_id,file_import_id FROM source_rows
                WHERE classification='quarantined_source_conflict'
                UNION
                SELECT source_row_id,file_import_id FROM source_rows
                WHERE anomaly_status='corrupt_placeholder_u0026'
                UNION
                SELECT source_row_id,file_import_id FROM wikidict_namespace_quarantines
                WHERE qa_run_id=?
                UNION
                SELECT forward_source_row_id,forward_file_import_id
                FROM wikidict_reciprocal_disagreements WHERE qa_run_id=?
                UNION
                SELECT reverse_source_row_id,reverse_file_import_id
                FROM wikidict_reciprocal_disagreements WHERE qa_run_id=?
            )
            SELECT file_import_id,COUNT(*) AS rows FROM quarantined GROUP BY file_import_id
            """,
            (qa_run_id, qa_run_id, qa_run_id),
        ):
            bucket(str(row["file_import_id"]))["qa_quarantined_rows"] = int(row["rows"])
        return result

    @staticmethod
    def _audit_raw_file(
        connection: sqlite3.Connection, file_import: sqlite3.Row
    ) -> Dict[str, int]:
        """Reconstruct one exact Git blob from immutable ordered source rows."""

        expected_bytes = int(file_import["byte_length"])
        sha256 = hashlib.sha256()
        git_sha1 = hashlib.sha1(
            ("blob %d\0" % expected_bytes).encode("ascii")
        )
        expected_line = 0
        expected_offset = 0
        maximum_payload = 0
        unterminated_rows = 0
        prior_unterminated = False
        expected_row_kind = (
            "pair" if file_import["row_format"] == "pair_tsv" else "wordlist"
        )
        for row in connection.execute(
            """
            SELECT line_number,byte_offset,raw_row_bytes,raw_row_sha256,
                   line_terminated,row_kind,source_language,target_language,
                   source_text_utf8,source_text_sha256,
                   target_text_utf8,target_text_sha256
            FROM source_rows
            WHERE file_import_id=? ORDER BY line_number
            """,
            (file_import["file_import_id"],),
        ):
            if prior_unterminated:
                _fail(
                    "raw_byte_integrity_mismatch",
                    "an unterminated source row may only be the final row",
                )
            expected_line += 1
            raw = bytes(row["raw_row_bytes"])
            source = bytes(row["source_text_utf8"])
            target = (
                bytes(row["target_text_utf8"])
                if row["target_text_utf8"] is not None
                else None
            )
            line_terminated = int(row["line_terminated"])
            expected_raw = (
                source + b"\t" + target
                if expected_row_kind == "pair" and target is not None
                else source
            )
            if (
                int(row["line_number"]) != expected_line
                or int(row["byte_offset"]) != expected_offset
                or row["row_kind"] != expected_row_kind
                or row["source_language"] != file_import["source_language"]
                or row["target_language"] != file_import["target_language"]
                or (expected_row_kind == "pair") != (target is not None)
                or line_terminated not in (0, 1)
                or raw != expected_raw
                or row["raw_row_sha256"] != _sha256(raw)
                or row["source_text_sha256"] != _sha256(source)
                or (
                    target is None
                    and row["target_text_sha256"] is not None
                )
                or (
                    target is not None
                    and row["target_text_sha256"] != _sha256(target)
                )
            ):
                _fail(
                    "raw_byte_integrity_mismatch",
                    "source row bytes, hashes, fields, or ordered offsets differ",
                )
            sha256.update(raw)
            git_sha1.update(raw)
            expected_offset += len(raw)
            maximum_payload = max(maximum_payload, len(raw))
            if line_terminated:
                sha256.update(b"\n")
                git_sha1.update(b"\n")
                expected_offset += 1
            else:
                prior_unterminated = True
                unterminated_rows += 1
        if (
            expected_line != int(file_import["row_count"])
            or expected_offset != expected_bytes
            or sha256.hexdigest() != file_import["artifact_sha256"]
            or git_sha1.hexdigest() != file_import["git_blob_oid"]
        ):
            _fail(
                "raw_byte_integrity_mismatch",
                "ordered source rows do not reconstruct the pinned artifact",
            )
        return {
            "count_rows": expected_line,
            "reconstructed_bytes": expected_offset,
            "maximum_payload_bytes": maximum_payload,
            "unterminated_rows": unterminated_rows,
        }

    def _data_file_records(
        self,
        connection: sqlite3.Connection,
        imports_by_artifact: Mapping[str, sqlite3.Row],
        qa_run_id: str,
    ) -> List[Dict[str, Any]]:
        qa_maps = self._qa_maps(connection, qa_run_id)
        records = []
        for artifact in self.registry["artifacts"]:
            row = imports_by_artifact[artifact["artifact_id"]]
            file_import_id = str(row["file_import_id"])
            observed = self._audit_raw_file(connection, row)
            if (
                observed["count_rows"] != int(row["row_count"])
                or observed["reconstructed_bytes"] != int(row["byte_length"])
            ):
                _fail(
                    "physical_row_count_mismatch",
                    "source rows do not reconstruct the file row/byte closure",
                )
            qa = qa_maps.get(file_import_id, {})
            summary = {
                "physical_rows": int(row["row_count"]),
                "observation_rows": int(row["observation_rows"]),
                "duplicate_rows": int(row["duplicate_rows"]),
                "conflict_rows": int(row["conflict_rows"]),
                "parser_anomaly_rows": int(row["anomaly_rows"]),
                "parser_semantic_quarantine_rows": int(row["semantic_quarantine_rows"]),
                "namespace_fact_count": int(qa.get("namespace_fact_count", 0)),
                "namespace_quarantined_rows": int(qa.get("namespace_quarantined_rows", 0)),
                "known_non_main_namespace_rows": int(qa.get("known_non_main_namespace_rows", 0)),
                "unknown_colon_prefix_rows": int(qa.get("unknown_colon_prefix_rows", 0)),
                "unknown_namespace_rows": int(row["row_count"]) - int(qa.get("namespace_quarantined_rows", 0)),
                "anomaly_fact_count": int(qa.get("anomaly_fact_count", 0)),
                "anomaly_rows": int(qa.get("anomaly_rows", 0)),
                "anomaly_occurrences": int(qa.get("anomaly_occurrences", 0)),
                "reciprocal_disagreement_memberships": int(qa.get("reciprocal_disagreement_memberships", 0)),
                "reciprocal_member_rows": int(qa.get("reciprocal_member_rows", 0)),
                "qa_quarantined_rows": int(qa.get("qa_quarantined_rows", 0)),
                "classified_namespace_zero_rows": 0,
                "discovery_eligible_rows": 0,
                "gap_job_eligible_rows": 0,
                "card_job_eligible_rows": 0,
            }
            records.append(
                {
                    "artifact_id": artifact["artifact_id"],
                    "artifact_kind": artifact["artifact_kind"],
                    "row_format": artifact["row_format"],
                    "source_language": row["source_language"],
                    "target_language": row["target_language"],
                    "wordlist_language": artifact["language"],
                    "segment": artifact["segment"],
                    "owner_language": artifact["owner_language"],
                    "source_path": row["source_path"],
                    "file_id": row["file_id"],
                    "file_import_id": file_import_id,
                    "artifact_sha256": row["artifact_sha256"],
                    "git_blob_oid": row["git_blob_oid"],
                    "source_revision": row["source_revision"],
                    "license_identifier": row["license_identifier"],
                    "byte_length": int(row["byte_length"]),
                    "reconstructed_byte_length": observed["reconstructed_bytes"],
                    "maximum_raw_row_payload_bytes": observed[
                        "maximum_payload_bytes"
                    ],
                    "unterminated_rows": observed["unterminated_rows"],
                    "row_stream_sha256": row["row_stream_sha256"],
                    "classification_sha256": row["classification_sha256"],
                    "semantic_status": row["semantic_status"],
                    "namespace_status": row["namespace_status"],
                    "qa_summary": summary,
                }
            )
        records.sort(key=lambda row: (row["source_path"], row["artifact_id"]))
        return records

    @staticmethod
    def _assert_global_qa(data_files: Sequence[Mapping[str, Any]], qa: sqlite3.Row) -> Dict[str, Any]:
        summaries = [row["qa_summary"] for row in data_files]
        totals = _sum_fields(summaries, _QA_SUM_FIELDS)
        expected = {
            "physical_rows": int(qa["physical_rows"]),
            "classified_namespace_zero_rows": int(qa["classified_namespace_zero_rows"]),
            "namespace_quarantined_rows": int(qa["namespace_quarantined_rows"]),
            "known_non_main_namespace_rows": int(qa["known_non_main_namespace_rows"]),
            "unknown_colon_prefix_rows": int(qa["unknown_colon_prefix_rows"]),
            "unknown_namespace_rows": int(qa["unknown_namespace_rows"]),
            "qa_quarantined_rows": int(qa["quarantined_rows"]),
            "namespace_fact_count": int(qa["namespace_fact_count"]),
            "anomaly_fact_count": int(qa["anomaly_fact_count"]),
            "anomaly_rows": int(qa["anomaly_rows"]),
            "anomaly_occurrences": int(qa["anomaly_occurrences"]),
            "reciprocal_member_rows": int(qa["reciprocal_member_rows"]),
            "discovery_eligible_rows": int(qa["discovery_eligible_rows"]),
            "gap_job_eligible_rows": int(qa["gap_job_eligible_rows"]),
            "card_job_eligible_rows": int(qa["card_job_eligible_rows"]),
        }
        if any(totals[field] != value for field, value in expected.items()):
            _fail("qa_summary_mismatch", "per-file QA summary does not close the current receipt")
        totals["reciprocal_disagreement_count"] = int(qa["reciprocal_disagreement_count"])
        totals["facts_sha256"] = str(qa["facts_sha256"])
        totals["policy_version"] = str(qa["policy_version"])
        totals["prefix_registry_sha256"] = str(qa["prefix_registry_sha256"])
        totals["status"] = str(qa["status"])
        return totals

    def _assert_acceptance_oracle(
        self, data_files: Sequence[Mapping[str, Any]]
    ) -> Dict[str, Any]:
        expected = self.registry["acceptance_oracle"]
        owner_rows = [
            {
                "language": language,
                "physical_rows": sum(
                    int(row["qa_summary"]["physical_rows"])
                    for row in data_files
                    if row["owner_language"] == language
                ),
            }
            for language in self.registry["languages"]
        ]
        actual = {
            "oracle_id": expected["oracle_id"],
            "physical_data_file_count": len(data_files),
            "total_byte_length": sum(int(row["byte_length"]) for row in data_files),
            "total_physical_rows": sum(
                int(row["qa_summary"]["physical_rows"]) for row in data_files
            ),
            "pair_file_count": sum(row["row_format"] == "pair_tsv" for row in data_files),
            "pair_physical_rows": sum(
                int(row["qa_summary"]["physical_rows"])
                for row in data_files
                if row["row_format"] == "pair_tsv"
            ),
            "wordlist_file_count": sum(
                row["row_format"] == "wordlist" for row in data_files
            ),
            "wordlist_physical_rows": sum(
                int(row["qa_summary"]["physical_rows"])
                for row in data_files
                if row["row_format"] == "wordlist"
            ),
            "duplicate_rows": sum(
                int(row["qa_summary"]["duplicate_rows"]) for row in data_files
            ),
            "conflict_rows": sum(
                int(row["qa_summary"]["conflict_rows"]) for row in data_files
            ),
            "maximum_raw_row_payload_bytes": max(
                int(row["maximum_raw_row_payload_bytes"]) for row in data_files
            ),
            "unterminated_rows": sum(
                int(row["unterminated_rows"]) for row in data_files
            ),
            "owner_physical_rows": owner_rows,
        }
        if actual != expected:
            _fail(
                "physical_acceptance_oracle_mismatch",
                "imported row/byte closure differs from the external registry oracle",
            )
        return {
            "status": "verified",
            "oracle": actual,
            "oracle_sha256": _json_digest(actual),
        }

    def _topology(
        self, files_by_artifact: Mapping[str, Mapping[str, Any]]
    ) -> Dict[str, Any]:
        rows = []
        available_by_pair = {}
        for direction in self.registry["directions"]:
            pair = (direction["source_language"], direction["target_language"])
            if direction["availability_status"] == AVAILABLE:
                data_file = files_by_artifact[str(direction["artifact_id"])]
                row = {
                    "source_language": pair[0],
                    "target_language": pair[1],
                    "result_status": "available_legacy_title_alignment",
                    "availability_status": AVAILABLE,
                    "artifact_id": direction["artifact_id"],
                    "file_import_id": data_file["file_import_id"],
                    "owner_language": data_file["owner_language"],
                    "physical_rows": data_file["qa_summary"]["physical_rows"],
                    "resource_debt": None,
                    "truth_boundary": TRUTH_BOUNDARY,
                    "discovery_eligible": False,
                }
                available_by_pair[pair] = True
            else:
                row = {
                    "source_language": pair[0],
                    "target_language": pair[1],
                    "result_status": RESOURCE_DEBT,
                    "availability_status": direction["availability_status"],
                    "artifact_id": None,
                    "file_import_id": None,
                    "owner_language": pair[1],
                    "physical_rows": None,
                    "resource_debt": {
                        "code": direction["debt_code"],
                        "truth_boundary": COVERAGE_TRUTH,
                    },
                    "truth_boundary": COVERAGE_TRUTH,
                    "discovery_eligible": False,
                }
                available_by_pair[pair] = False
            rows.append(row)

        reciprocal = one_way = absent = 0
        unordered = []
        for language_a, language_b in combinations(self.registry["languages"], 2):
            forward = available_by_pair[(language_a, language_b)]
            reverse = available_by_pair[(language_b, language_a)]
            status = "reciprocal" if forward and reverse else "one_way" if forward or reverse else "absent"
            reciprocal += status == "reciprocal"
            one_way += status == "one_way"
            absent += status == "absent"
            unordered.append(
                {
                    "language_a": language_a,
                    "language_b": language_b,
                    "status": status,
                    "a_to_b_available": forward,
                    "b_to_a_available": reverse,
                }
            )
        summary = {
            "ordered_direction_count": len(rows),
            "available_direction_count": sum(row["availability_status"] == AVAILABLE for row in rows),
            "resource_debt_direction_count": sum(row["availability_status"] != AVAILABLE for row in rows),
            "unordered_pair_count": len(unordered),
            "reciprocal_unordered_pair_count": reciprocal,
            "one_way_unordered_pair_count": one_way,
            "absent_unordered_pair_count": absent,
        }
        basis = {"summary": summary, "directions": rows, "unordered_pairs": unordered}
        return {**basis, "coverage_sha256": _json_digest(basis)}

    @staticmethod
    def _witness(connection: sqlite3.Connection, file_import_id: str, qa_run_id: str) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT source_row.*,gate.qa_eligibility
            FROM source_rows AS source_row
            JOIN wikidict_legacy_row_gate AS gate
              ON gate.qa_run_id=? AND gate.source_row_id=source_row.source_row_id
            WHERE source_row.file_import_id=?
            ORDER BY source_row.line_number LIMIT 1
            """,
            (qa_run_id, file_import_id),
        ).fetchone()
        if row is None:
            _fail("offline_fixture_unavailable", "every sealed data file needs a replay witness")
        return row

    @staticmethod
    def _pointer(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "source_row_id": row["source_row_id"],
            "file_import_id": row["file_import_id"],
            "line_number": int(row["line_number"]),
            "source_text_utf8_hex": bytes(row["source_text_utf8"]).hex(),
            "source_text_sha256": row["source_text_sha256"],
            "target_text_utf8_hex": (
                bytes(row["target_text_utf8"]).hex() if row["target_text_utf8"] is not None else None
            ),
            "target_text_sha256": row["target_text_sha256"],
            "raw_row_sha256": row["raw_row_sha256"],
            "qa_eligibility": row["qa_eligibility"],
        }

    def _offline_fixtures(
        self,
        connection: sqlite3.Connection,
        qa_run_id: str,
        files_by_artifact: Mapping[str, Mapping[str, Any]],
        topology: Mapping[str, Any],
    ) -> Dict[str, Any]:
        wordlist_artifacts: Dict[str, List[Mapping[str, Any]]] = {
            language: [] for language in self.registry["languages"]
        }
        for artifact in self.registry["artifacts"]:
            if artifact["row_format"] == "wordlist":
                wordlist_artifacts[str(artifact["language"])].append(artifact)
        exact = []
        prefix = []
        for language in self.registry["languages"]:
            artifact = sorted(
                wordlist_artifacts[language], key=lambda row: (row["source_path"], row["artifact_id"])
            )[0]
            data_file = files_by_artifact[artifact["artifact_id"]]
            witness = self._witness(connection, str(data_file["file_import_id"]), qa_run_id)
            pointer = self._pointer(witness)
            text_bytes = bytes(witness["source_text_utf8"])
            try:
                prefix_bytes = text_bytes.decode("utf-8")[0].encode("utf-8")
            except (UnicodeDecodeError, IndexError) as exc:
                raise WikidictSliceError("offline_fixture_invalid_utf8", "fixture text is not non-empty UTF-8") from exc
            exact.append(
                {
                    "language": language,
                    "query_kind": "exact_source_utf8",
                    "query_utf8_hex": text_bytes.hex(),
                    "normalization": "none",
                    "expected": pointer,
                    "truth_status": "monolingual_title_membership_only",
                    "discovery_eligible": False,
                }
            )
            prefix.append(
                {
                    "language": language,
                    "query_kind": "source_utf8_prefix_witness",
                    "prefix_utf8_hex": prefix_bytes.hex(),
                    "normalization": "none",
                    "replay_locator": {
                        "file_import_id": pointer["file_import_id"],
                        "line_number": pointer["line_number"],
                    },
                    "expected": pointer,
                    "assertion": "source_text_utf8 starts with prefix_utf8 exactly",
                    "discovery_eligible": False,
                }
            )
        direction_fixtures = []
        for direction in topology["directions"]:
            if direction["availability_status"] == AVAILABLE:
                witness = self._witness(connection, str(direction["file_import_id"]), qa_run_id)
                direction_fixtures.append(
                    {
                        "source_language": direction["source_language"],
                        "target_language": direction["target_language"],
                        "result_status": direction["result_status"],
                        "artifact_id": direction["artifact_id"],
                        "expected": self._pointer(witness),
                        "truth_status": "interwiki_title_alignment_only",
                        "discovery_eligible": False,
                    }
                )
            else:
                direction_fixtures.append(
                    {
                        "source_language": direction["source_language"],
                        "target_language": direction["target_language"],
                        "result_status": RESOURCE_DEBT,
                        "artifact_id": None,
                        "expected": {
                            "error_code": direction["availability_status"],
                            "meaning": COVERAGE_TRUTH,
                        },
                        "truth_status": "resource_debt_only",
                        "discovery_eligible": False,
                    }
                )
        basis = {
            "schema_version": OFFLINE_FIXTURE_SCHEMA,
            "network_required": False,
            "adapter_required": False,
            "exact": exact,
            "prefix": prefix,
            "directions": direction_fixtures,
        }
        return {**basis, "fixtures_sha256": _json_digest(basis)}

    def _slices(
        self,
        data_files: Sequence[Mapping[str, Any]],
        topology: Mapping[str, Any],
        fixtures: Mapping[str, Any],
    ) -> List[Dict[str, Any]]:
        slices = []
        for language in self.registry["languages"]:
            owned = [row for row in data_files if row["owner_language"] == language]
            wordlists = [row for row in owned if row["row_format"] == "wordlist"]
            owned_pairs = [row for row in owned if row["row_format"] == "pair_tsv"]
            referenced_pairs = [
                row
                for row in data_files
                if row["row_format"] == "pair_tsv"
                and row["source_language"] == language
                and row["owner_language"] != language
            ]
            outgoing = [row for row in topology["directions"] if row["source_language"] == language]
            incoming = [row for row in topology["directions"] if row["target_language"] == language]
            qa_summary = _sum_fields([row["qa_summary"] for row in owned], _QA_SUM_FIELDS)
            basis = {
                "schema_version": "hapa.language.wikidict-language-slice.v1",
                "language": language,
                "ownership_rule": "pair_by_target_wordlist_by_source",
                "owned_physical_file_ids": [row["file_import_id"] for row in owned],
                "owned_pair_file_ids": [row["file_import_id"] for row in owned_pairs],
                "owned_wordlist_file_ids": [row["file_import_id"] for row in wordlists],
                "referenced_source_pair_file_ids": [row["file_import_id"] for row in referenced_pairs],
                "physical_file_count": len(owned),
                "physical_row_count": qa_summary["physical_rows"],
                "qa_summary": qa_summary,
                "outgoing_directions": outgoing,
                "incoming_directions": incoming,
                "offline_fixture_refs": {
                    "exact_language": language,
                    "prefix_language": language,
                    "direction_count": len(outgoing),
                    "fixtures_sha256": fixtures["fixtures_sha256"],
                },
                "truth_boundary": TRUTH_BOUNDARY,
                "accepted_for_teaching": False,
                "discovery_eligible_rows": 0,
            }
            slices.append({**basis, "slice_manifest_sha256": _json_digest(basis)})
        return slices

    def seal(
        self,
        import_run_id: str,
        qa_run_id: str,
        acquisition_receipt: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Return a deterministic seal from one SQLite read transaction.

        No table or source row is added, updated, or deleted.  The returned
        stable content digest excludes acquisition custody identifiers; the
        custody digest separately binds their exact terminal receipts.  The
        supplied verified acquisition receipt is required to bind repository
        tree OIDs and the complete snapshot inventory, neither of which is
        duplicated into the corpus import tables.
        """

        import_run_id = _identifier(import_run_id, "import_run_id")
        qa_run_id = _identifier(qa_run_id, "qa_run_id")
        connection = self.corpus.connect()
        try:
            connection.execute("BEGIN")
            try:
                qa_audit = WikidictNamespaceQA._audit_connection(
                    connection, qa_run_id, full=True
                )
            except WikidictQAError as exc:
                raise WikidictSliceError("qa_audit_failed", "current full QA audit failed") from exc
            if not qa_audit["ok"] or qa_audit["integrity_tier"] != "full_source_rederivation":
                _fail("qa_audit_failed", "current full QA audit did not close")
            authority, import_receipt, qa = self._load_authority(
                connection, import_run_id, qa_run_id
            )
            acquisition_evidence = self._verify_acquisition_receipt(
                authority, acquisition_receipt
            )
            if authority["catalog_id"] != self.registry["source_registry"]["catalog_id"]:
                _fail("catalog_identity_mismatch", "dataset catalog does not match slice registry")
            inventory, file_receipts, imports_by_artifact, source_evidence = self._load_files(
                connection, authority, import_receipt
            )
            data_files = self._data_file_records(connection, imports_by_artifact, qa_run_id)
            global_qa = self._assert_global_qa(data_files, qa)
            acceptance = self._assert_acceptance_oracle(data_files)
            expected_totals = {
                "inventory_files": len(inventory),
                "data_files": len(data_files),
                "pair_files": sum(row["row_format"] == "pair_tsv" for row in data_files),
                "wordlist_files": sum(row["row_format"] == "wordlist" for row in data_files),
                "bytes": sum(int(row["byte_length"]) for row in data_files),
                "rows": global_qa["physical_rows"],
                "observation_rows": global_qa["observation_rows"],
                "duplicate_rows": global_qa["duplicate_rows"],
                "conflict_rows": global_qa["conflict_rows"],
                "anomaly_rows": global_qa["parser_anomaly_rows"],
                "semantic_quarantine_rows": global_qa[
                    "parser_semantic_quarantine_rows"
                ],
                "titles_written": 0,
                "directed_edges_written": 0,
            }
            expected_status = (
                "verified_with_quarantine"
                if expected_totals["semantic_quarantine_rows"]
                else "verified"
            )
            if (
                import_receipt.get("totals") != expected_totals
                or import_receipt.get("status") != expected_status
                or int(authority["imported_rows"]) != global_qa["physical_rows"]
                or int(authority["rejected_rows"])
                != global_qa["parser_semantic_quarantine_rows"]
            ):
                _fail(
                    "import_row_count_mismatch",
                    "terminal import totals differ from physical and QA closure",
                )
            files_by_artifact = {row["artifact_id"]: row for row in data_files}
            topology = self._topology(files_by_artifact)
            fixtures = self._offline_fixtures(
                connection, qa_run_id, files_by_artifact, topology
            )
            slices = self._slices(data_files, topology, fixtures)
            owner_refs = [file_id for item in slices for file_id in item["owned_physical_file_ids"]]
            all_file_ids = [row["file_import_id"] for row in data_files]
            if len(owner_refs) != len(set(owner_refs)) or set(owner_refs) != set(all_file_ids):
                _fail("physical_ownership_mismatch", "every physical data file must have exactly one owner")

            stable_content = {
                "schema_version": SLICE_CONTENT_SCHEMA,
                "projection_kind": "shared_atomic_logical_projection",
                "registry": {
                    "registry_id": self.registry["registry_id"],
                    "registry_version": self.registry["registry_version"],
                    "registry_sha256": self.registry_digest,
                    "source_registry": self.registry["source_registry"],
                    "languages": self.registry["languages"],
                    "limitations": self.registry["limitations"],
                },
                "source_identity": {
                    "snapshot_id": authority["snapshot_id"],
                    "snapshot_manifest_sha256": authority["snapshot_manifest_sha256"],
                    "source_manifest_sha256": authority["source_manifest_sha256"],
                    "import_run_id": authority["import_run_id"],
                    "import_digest": authority["import_digest"],
                    "parser_version": authority["parser_version"],
                    "qa_run_id": qa_run_id,
                    "qa_facts_sha256": qa["facts_sha256"],
                    "qa_policy_version": qa["policy_version"],
                    "qa_prefix_registry_sha256": qa["prefix_registry_sha256"],
                    "truth_boundary": TRUTH_BOUNDARY,
                    **acquisition_evidence["stable"],
                },
                "inventory_summary": {
                    "logical_inventory_file_count": len(inventory),
                    "physical_data_file_count": len(data_files),
                    "source_evidence_file_count": len(source_evidence),
                    "unique_content_blob_count": len({row["artifact_sha256"] for row in inventory}),
                    "physical_row_count": global_qa["physical_rows"],
                    "ownership_rule": "pair_by_target_wordlist_by_source",
                    "acceptance_oracle_sha256": acceptance["oracle_sha256"],
                },
                "physical_acceptance": acceptance,
                "source_evidence_files": source_evidence,
                "physical_data_files": data_files,
                "global_qa_summary": global_qa,
                "topology": topology,
                "language_slices": slices,
                "offline_fixtures": fixtures,
                "truth_and_inference_boundary": {
                    "title_alignment_is_lexical_equivalence": False,
                    "missing_artifact_is_lexical_absence": False,
                    "accepted_for_teaching": False,
                    "discovery_eligible_rows": 0,
                    "inferred_fields": [],
                    "not_inferred": [
                        "script",
                        "script_variant",
                        "regional_variety",
                        "lemma",
                        "morphology",
                        "tokenization",
                        "lexical_sense",
                    ],
                    "adapter_status": "not_required_exact_source_bytes_only",
                },
            }
            stable_content_sha256 = _json_digest(stable_content)
            custody = {
                "schema_version": SLICE_CUSTODY_SCHEMA,
                "stable_content_sha256": stable_content_sha256,
                "dataset_id": authority["dataset_id"],
                "import_run_id": authority["import_run_id"],
                "terminal_import_receipt_sha256": authority["import_receipt_sha256"],
                "acquisition": acquisition_evidence["custody"],
                "qa_run_id": qa_run_id,
                "qa_receipt_sha256": qa["receipt_sha256"],
                "receipt_storage": {
                    "terminal_import": "corpus.import_runs.receipt_json",
                    "acquisition": "state_root acquisition receipt referenced by exact digest",
                    "qa": "corpus.wikidict_qa_runs.receipt_json",
                },
            }
            custody_receipt_sha256 = _json_digest(custody)
            projection_id = stable_id("wikidict-slice-projection", stable_content_sha256)
            basis = {
                "schema_version": SLICE_RECEIPT_SCHEMA,
                "projection_id": projection_id,
                "status": "sealed",
                "stable_content_sha256": stable_content_sha256,
                "custody_receipt_sha256": custody_receipt_sha256,
                "stable_content": stable_content,
                "custody": custody,
            }
            receipt = {**basis, "receipt_sha256": _json_digest(basis)}
            connection.rollback()
            return receipt
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def seal_wikidict_language_slices(
    corpus: CorpusStore,
    catalog: Mapping[str, Any],
    import_run_id: str,
    qa_run_id: str,
    acquisition_receipt: Mapping[str, Any],
) -> Dict[str, Any]:
    """Seal the pinned catalog projection through the closed public entry point."""

    return WikidictSliceProjector(corpus, registry_from_catalog(catalog)).seal(
        import_run_id, qa_run_id, acquisition_receipt
    )
