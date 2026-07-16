"""Rebuildable search and hot-cache projections over canonical SQLite truth.

The local corpus remains authoritative.  This module only creates bounded,
digest-bound payloads suitable for Elasticsearch bulk indexing and Redis hot
query caching.  It deliberately contains no network client and no credential
handling: delivery belongs to an explicit operator/runtime adapter.
"""

from __future__ import annotations

import datetime as _datetime
import hashlib
import json
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .corpus import CorpusStore
from .events import canonical_json, utc_now


SEARCH_DOCUMENT_SCHEMA = "hapa.language.multilingual-search-document.v1"
SEARCH_BATCH_SCHEMA = "hapa.language.multilingual-search-batch.v1"
HOT_QUERY_SCHEMA = "hapa.language.hot-query-cache-record.v1"
SHADOW_BENCHMARK_SCHEMA = "hapa.language.hybrid-shadow-benchmark.v1"

MAX_SEARCH_BATCH = 500
MAX_ALIASES_PER_DOCUMENT = 64
MAX_HOT_ITEMS = 100
MAX_HOT_BYTES = 1024 * 1024
MAX_HOT_TTL_SECONDS = 3600
MAX_BENCHMARK_SAMPLES = 10000

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_INDEX = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")


class HybridStorageError(RuntimeError):
    """A projection input or shadow comparison failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _text(value: Any, field: str, *, max_bytes: int = 4096) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > max_bytes
    ):
        raise HybridStorageError("field_invalid", "%s is outside its text bound" % field)
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise HybridStorageError("digest_invalid", "%s must be a lowercase sha256" % field)
    return value


def _language(value: Any) -> str:
    result = _text(value, "language", max_bytes=64)
    if _LANGUAGE.fullmatch(result) is None:
        raise HybridStorageError("language_invalid", "language is not a bounded tag")
    return result.lower()


def _positive_int(value: Any, field: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise HybridStorageError(
            "bound_invalid", "%s must be between 1 and %d" % (field, maximum)
        )
    return value


def _canonical_copy(value: Any) -> Any:
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise HybridStorageError("json_invalid", "projection value is not canonical JSON") from exc


def _document_digest(value: Mapping[str, Any]) -> str:
    return _digest_json({key: item for key, item in value.items() if key != "projection_sha256"})


def _parse_utc(value: Any, field: str) -> _datetime.datetime:
    text = _text(value, field, max_bytes=64)
    if not text.endswith("Z"):
        raise HybridStorageError("timestamp_invalid", "%s must be UTC" % field)
    try:
        parsed = _datetime.datetime.fromisoformat(text[:-1] + "+00:00")
    except ValueError as exc:
        raise HybridStorageError("timestamp_invalid", "%s is not ISO-8601" % field) from exc
    if parsed.tzinfo != _datetime.timezone.utc:
        raise HybridStorageError("timestamp_invalid", "%s must be UTC" % field)
    return parsed


def _format_utc(value: _datetime.datetime) -> str:
    return value.astimezone(_datetime.timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def build_search_document(
    row: Mapping[str, Any],
    aliases: Sequence[Mapping[str, Any]],
    *,
    source_snapshot_id: str,
    source_snapshot_sha256: str,
) -> Dict[str, Any]:
    """Create one non-authoritative search document from a canonical title."""

    if not isinstance(row, Mapping):
        raise HybridStorageError("row_invalid", "canonical title must be an object")
    title_id = _text(row.get("title_id"), "title_id", max_bytes=512)
    language = _language(row.get("language"))
    display_text = _text(row.get("display_text"), "display_text")
    nfc_text = _text(row.get("nfc_text"), "nfc_text")
    display_sha256 = _digest(row.get("display_sha256"), "display_sha256")
    namespace = row.get("namespace")
    if isinstance(namespace, bool) or namespace != 0:
        raise HybridStorageError(
            "search_ineligible", "only canonical namespace-zero titles are search eligible"
        )
    if hashlib.sha256(display_text.encode("utf-8")).hexdigest() != display_sha256:
        raise HybridStorageError("title_digest_mismatch", "display text does not match its digest")
    if unicodedata.normalize("NFC", display_text) != nfc_text:
        raise HybridStorageError("title_normalization_mismatch", "title NFC projection is invalid")
    source_snapshot_id = _text(source_snapshot_id, "source_snapshot_id", max_bytes=512)
    source_snapshot_sha256 = _digest(source_snapshot_sha256, "source_snapshot_sha256")
    if not isinstance(aliases, Sequence) or isinstance(aliases, (str, bytes)):
        raise HybridStorageError("aliases_invalid", "aliases must be a sequence")
    if len(aliases) > MAX_ALIASES_PER_DOCUMENT:
        raise HybridStorageError("aliases_unbounded", "search alias count exceeds its bound")
    projected_aliases: List[Dict[str, str]] = []
    seen = set()
    for index, alias in enumerate(aliases):
        if not isinstance(alias, Mapping):
            raise HybridStorageError("alias_invalid", "search alias must be an object")
        alias_title_id = _text(
            alias.get("title_id", title_id), "aliases[%d].title_id" % index, max_bytes=512
        )
        alias_language = _language(alias.get("language", language))
        if alias_title_id != title_id or alias_language != language:
            raise HybridStorageError("alias_identity_mismatch", "search alias changed title identity")
        projected = {
            "alias_kind": _text(alias.get("alias_kind"), "aliases[%d].alias_kind" % index, max_bytes=64),
            "alias_text": _text(alias.get("alias_text"), "aliases[%d].alias_text" % index),
            "alias_nfc": _text(alias.get("alias_nfc"), "aliases[%d].alias_nfc" % index),
            "search_text": _text(alias.get("search_text"), "aliases[%d].search_text" % index),
        }
        if projected["alias_kind"] not in {
            "nfc",
            "search",
            "source_alias",
            "redirect",
            "transliteration",
        }:
            raise HybridStorageError("alias_invalid", "search alias kind is not supported")
        if (
            unicodedata.normalize("NFC", projected["alias_text"])
            != projected["alias_nfc"]
            or unicodedata.normalize("NFC", projected["alias_text"].casefold())
            != projected["search_text"]
        ):
            raise HybridStorageError("alias_invalid", "search alias normalization is invalid")
        identity = canonical_json(projected)
        if identity in seen:
            raise HybridStorageError("alias_duplicate", "search aliases must be unique")
        seen.add(identity)
        projected_aliases.append(projected)
    projected_aliases.sort(
        key=lambda item: (
            item["search_text"], item["alias_kind"], item["alias_text"], item["alias_nfc"]
        )
    )
    basis: Dict[str, Any] = {
        "schema_version": SEARCH_DOCUMENT_SCHEMA,
        "document_id": title_id,
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_sha256": source_snapshot_sha256,
        "language": language,
        "display_text": display_text,
        "display_sha256": display_sha256,
        "nfc_text": nfc_text,
        "aliases": projected_aliases,
        "eligibility": "canonical_namespace_zero_search_only",
        "truth_boundary": {
            "authoritative_store": "hapa_language_sqlite",
            "projection_role": "rebuildable_search_only",
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
        },
    }
    return {**basis, "projection_sha256": _digest_json(basis)}


def validate_search_document(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise HybridStorageError("document_invalid", "search document must be an object")
    document = _canonical_copy(value)
    required = {
        "schema_version",
        "document_id",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "language",
        "display_text",
        "display_sha256",
        "nfc_text",
        "aliases",
        "eligibility",
        "truth_boundary",
        "projection_sha256",
    }
    boundary = document.get("truth_boundary")
    if set(document) != required or document.get("schema_version") != SEARCH_DOCUMENT_SCHEMA:
        raise HybridStorageError("document_invalid", "search document fields are not closed")
    if (
        document.get("eligibility") != "canonical_namespace_zero_search_only"
        or not isinstance(boundary, Mapping)
        or set(boundary)
        != {
            "authoritative_store",
            "projection_role",
            "lexical_equivalence_claimed",
            "accepted_for_teaching",
        }
        or boundary.get("authoritative_store") != "hapa_language_sqlite"
        or boundary.get("projection_role") != "rebuildable_search_only"
        or boundary.get("lexical_equivalence_claimed") is not False
        or boundary.get("accepted_for_teaching") is not False
        or document.get("projection_sha256") != _document_digest(document)
    ):
        raise HybridStorageError("document_invalid", "search document truth or digest is invalid")
    # Re-run the source-level validation without trusting the supplied digest.
    rebuilt = build_search_document(
        {
            "title_id": document.get("document_id"),
            "language": document.get("language"),
            "display_text": document.get("display_text"),
            "display_sha256": document.get("display_sha256"),
            "nfc_text": document.get("nfc_text"),
            "namespace": 0,
        },
        document.get("aliases"),
        source_snapshot_id=document.get("source_snapshot_id"),
        source_snapshot_sha256=document.get("source_snapshot_sha256"),
    )
    if canonical_json(rebuilt) != canonical_json(document):
        raise HybridStorageError("document_invalid", "search document is not canonical")
    return document


class SearchProjectionScanner:
    """Page namespace-zero titles from the canonical corpus in stable ID order."""

    def __init__(
        self,
        store: CorpusStore,
        *,
        source_snapshot_id: str,
        source_snapshot_sha256: str,
    ) -> None:
        self.store = store
        self.source_snapshot_id = _text(
            source_snapshot_id, "source_snapshot_id", max_bytes=512
        )
        self.source_snapshot_sha256 = _digest(
            source_snapshot_sha256, "source_snapshot_sha256"
        )

    def batch(self, *, after_title_id: Optional[str] = None, limit: int = 100) -> Dict[str, Any]:
        limit = _positive_int(limit, "limit", MAX_SEARCH_BATCH)
        after = "" if after_title_id is None else _text(
            after_title_id, "after_title_id", max_bytes=512
        )
        connection = self.store.connect()
        try:
            rows = connection.execute(
                """
                SELECT title_id,language,display_text,display_sha256,nfc_text,namespace
                FROM titles
                WHERE namespace=0 AND title_id>?
                ORDER BY title_id LIMIT ?
                """,
                (after, limit + 1),
            ).fetchall()
            selected = rows[:limit]
            aliases_by_title: Dict[str, List[Dict[str, Any]]] = {
                str(row["title_id"]): [] for row in selected
            }
            if selected:
                placeholders = ",".join("?" for _row in selected)
                alias_rows = connection.execute(
                    """
                    SELECT title_id,language,alias_kind,alias_text,alias_nfc,search_text
                    FROM title_aliases
                    WHERE title_id IN (%s)
                    ORDER BY title_id,search_text,alias_kind,alias_text,alias_nfc
                    """ % placeholders,
                    tuple(str(row["title_id"]) for row in selected),
                ).fetchall()
                for alias in alias_rows:
                    bucket = aliases_by_title[str(alias["title_id"])]
                    if len(bucket) >= MAX_ALIASES_PER_DOCUMENT:
                        raise HybridStorageError(
                            "aliases_unbounded", "canonical search alias count exceeds its bound"
                        )
                    bucket.append(dict(alias))
        finally:
            connection.close()
        documents = [
            build_search_document(
                dict(row),
                aliases_by_title[str(row["title_id"])],
                source_snapshot_id=self.source_snapshot_id,
                source_snapshot_sha256=self.source_snapshot_sha256,
            )
            for row in selected
        ]
        next_after = str(selected[-1]["title_id"]) if len(rows) > limit else None
        basis = {
            "schema_version": SEARCH_BATCH_SCHEMA,
            "source_snapshot_id": self.source_snapshot_id,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "after_title_id": after_title_id,
            "next_after_title_id": next_after,
            "documents": documents,
            "document_count": len(documents),
            "bounded": True,
            "authoritative_store": "hapa_language_sqlite",
            "projection_role": "rebuildable_search_only",
        }
        return {**basis, "batch_sha256": _digest_json(basis)}


def elasticsearch_bulk_ndjson(batch: Mapping[str, Any], *, index_name: str) -> bytes:
    """Encode a validated search batch as deterministic Elasticsearch bulk NDJSON."""

    if not isinstance(batch, Mapping) or batch.get("schema_version") != SEARCH_BATCH_SCHEMA:
        raise HybridStorageError("batch_invalid", "search batch schema is invalid")
    if not isinstance(index_name, str) or _INDEX.fullmatch(index_name) is None:
        raise HybridStorageError("index_invalid", "Elasticsearch index name is unsafe")
    required = {
        "schema_version",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "after_title_id",
        "next_after_title_id",
        "documents",
        "document_count",
        "bounded",
        "authoritative_store",
        "projection_role",
        "batch_sha256",
    }
    if set(batch) != required:
        raise HybridStorageError("batch_invalid", "search batch fields are not closed")
    documents = batch.get("documents")
    if not isinstance(documents, list) or len(documents) > MAX_SEARCH_BATCH:
        raise HybridStorageError("batch_invalid", "search documents are not bounded")
    basis = {key: _canonical_copy(value) for key, value in batch.items() if key != "batch_sha256"}
    if (
        batch.get("batch_sha256") != _digest_json(basis)
        or batch.get("document_count") != len(documents)
        or batch.get("bounded") is not True
        or batch.get("authoritative_store") != "hapa_language_sqlite"
        or batch.get("projection_role") != "rebuildable_search_only"
    ):
        raise HybridStorageError("batch_invalid", "search batch truth or digest is invalid")
    lines: List[str] = []
    seen = set()
    for value in documents:
        document = validate_search_document(value)
        document_id = document["document_id"]
        if (
            document["source_snapshot_id"] != batch.get("source_snapshot_id")
            or document["source_snapshot_sha256"] != batch.get("source_snapshot_sha256")
        ):
            raise HybridStorageError(
                "batch_snapshot_mismatch", "search document changed the batch snapshot"
            )
        if document_id in seen:
            raise HybridStorageError("batch_duplicate", "search batch repeats a document")
        seen.add(document_id)
        lines.append(canonical_json({"index": {"_id": document_id, "_index": index_name}}))
        lines.append(canonical_json(document))
    return (("\n".join(lines) + "\n") if lines else "").encode("utf-8")


def build_hot_query_record(
    query_result: Mapping[str, Any],
    *,
    ttl_seconds: int = 300,
    measured_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Bind a bounded canonical query result into a non-authoritative cache value."""

    ttl = _positive_int(ttl_seconds, "ttl_seconds", MAX_HOT_TTL_SECONDS)
    if not isinstance(query_result, Mapping):
        raise HybridStorageError("query_result_invalid", "query result must be an object")
    result = _canonical_copy(query_result)
    items = result.get("items")
    query = result.get("query")
    if (
        result.get("schema") != "hapa.language.wikidict-query-result.v1"
        or not isinstance(items, list)
        or len(items) > MAX_HOT_ITEMS
        or result.get("count") != len(items)
        or not isinstance(query, Mapping)
        or result.get("bounded") is not True
        or result.get("network_required") is not False
        or result.get("lexical_equivalence_claimed") is not False
        or result.get("accepted_for_teaching") is not False
    ):
        raise HybridStorageError("query_result_invalid", "query result is not safe to cache")
    claimed_digest = result.get("result_sha256")
    if claimed_digest != _digest_json(
        {key: item for key, item in result.items() if key != "result_sha256"}
    ):
        raise HybridStorageError("query_result_invalid", "query result digest does not verify")
    measured = utc_now() if measured_at is None else measured_at
    parsed = _parse_utc(measured, "measured_at")
    query_identity = {
        "snapshot_id": _text(result.get("snapshot_id"), "snapshot_id", max_bytes=512),
        "snapshot_kind": _text(result.get("snapshot_kind"), "snapshot_kind", max_bytes=64),
        "query": query,
    }
    query_sha256 = _digest_json(query_identity)
    basis = {
        "schema_version": HOT_QUERY_SCHEMA,
        "cache_key": "hapa-language:v1:query:%s" % query_sha256,
        "query_sha256": query_sha256,
        "source_result_sha256": claimed_digest,
        "measured_at": _format_utc(parsed),
        "expires_at": _format_utc(parsed + _datetime.timedelta(seconds=ttl)),
        "ttl_seconds": ttl,
        "result": result,
        "authority": "rebuildable_bounded_hot_result_not_truth",
    }
    record = {**basis, "record_sha256": _digest_json(basis)}
    if len(canonical_json(record).encode("utf-8")) > MAX_HOT_BYTES:
        raise HybridStorageError("cache_record_unbounded", "hot cache value exceeds its byte bound")
    return record


def encode_hot_query_record(record: Mapping[str, Any]) -> bytes:
    if not isinstance(record, Mapping) or record.get("schema_version") != HOT_QUERY_SCHEMA:
        raise HybridStorageError("cache_record_invalid", "hot cache record schema is invalid")
    copied = _canonical_copy(record)
    required = {
        "schema_version",
        "cache_key",
        "query_sha256",
        "source_result_sha256",
        "measured_at",
        "expires_at",
        "ttl_seconds",
        "result",
        "authority",
        "record_sha256",
    }
    if set(copied) != required:
        raise HybridStorageError("cache_record_invalid", "hot cache fields are not closed")
    basis = {key: item for key, item in copied.items() if key != "record_sha256"}
    measured = _parse_utc(copied.get("measured_at"), "measured_at")
    expires = _parse_utc(copied.get("expires_at"), "expires_at")
    ttl = copied.get("ttl_seconds")
    if (
        copied.get("record_sha256") != _digest_json(basis)
        or copied.get("authority") != "rebuildable_bounded_hot_result_not_truth"
        or isinstance(ttl, bool)
        or not isinstance(ttl, int)
        or expires - measured != _datetime.timedelta(seconds=ttl)
    ):
        raise HybridStorageError("cache_record_invalid", "hot cache record is inconsistent")
    rebuilt = build_hot_query_record(
        copied.get("result"), ttl_seconds=ttl, measured_at=copied.get("measured_at")
    )
    if canonical_json(rebuilt) != canonical_json(copied):
        raise HybridStorageError("cache_record_invalid", "hot cache record is not canonical")
    raw = (canonical_json(copied) + "\n").encode("utf-8")
    if len(raw) > MAX_HOT_BYTES:
        raise HybridStorageError("cache_record_unbounded", "hot cache value exceeds its byte bound")
    return raw


def _percentile(values: Sequence[int], percentile: int) -> int:
    ordered = sorted(values)
    index = max(0, ((len(ordered) * percentile + 99) // 100) - 1)
    return ordered[index]


def build_shadow_benchmark_receipt(
    samples: Sequence[Mapping[str, Any]], *, measured_at: Optional[str] = None
) -> Dict[str, Any]:
    """Compare exact result identities without granting a projection authority."""

    if not isinstance(samples, Sequence) or isinstance(samples, (str, bytes)):
        raise HybridStorageError("samples_invalid", "benchmark samples must be a sequence")
    if not samples or len(samples) > MAX_BENCHMARK_SAMPLES:
        raise HybridStorageError("samples_invalid", "benchmark sample count is outside its bound")
    normalized: List[Dict[str, Any]] = []
    sqlite_times: List[int] = []
    search_times: List[int] = []
    cache_times: List[int] = []
    parity_failures = 0
    seen = set()
    for index, sample in enumerate(samples):
        if not isinstance(sample, Mapping):
            raise HybridStorageError("sample_invalid", "benchmark sample must be an object")
        sample_id = _text(sample.get("sample_id"), "samples[%d].sample_id" % index, max_bytes=256)
        if sample_id in seen:
            raise HybridStorageError("sample_duplicate", "benchmark sample IDs must be unique")
        seen.add(sample_id)
        query_kind = _text(
            sample.get("query_kind"), "samples[%d].query_kind" % index, max_bytes=64
        )
        sqlite_ns = _positive_int(
            sample.get("sqlite_elapsed_ns"), "sqlite_elapsed_ns", 10**15
        )
        search_ns = _positive_int(
            sample.get("search_elapsed_ns"), "search_elapsed_ns", 10**15
        )
        cache_value = sample.get("cache_elapsed_ns")
        cache_ns = None
        if cache_value is not None:
            cache_ns = _positive_int(cache_value, "cache_elapsed_ns", 10**15)
            cache_times.append(cache_ns)
        sqlite_ids = sample.get("sqlite_ids")
        search_ids = sample.get("search_ids")
        cache_ids = sample.get("cache_ids")
        if (
            not isinstance(sqlite_ids, list)
            or not isinstance(search_ids, list)
            or any(not isinstance(item, str) or not item for item in sqlite_ids + search_ids)
            or (cache_ids is not None and not isinstance(cache_ids, list))
            or (isinstance(cache_ids, list) and any(not isinstance(item, str) or not item for item in cache_ids))
        ):
            raise HybridStorageError("sample_invalid", "benchmark identities must be text lists")
        search_parity = sqlite_ids == search_ids
        cache_parity = cache_ids is None or sqlite_ids == cache_ids
        if not search_parity or not cache_parity:
            parity_failures += 1
        normalized.append(
            {
                "sample_id": sample_id,
                "query_kind": query_kind,
                "sqlite_elapsed_ns": sqlite_ns,
                "search_elapsed_ns": search_ns,
                "cache_elapsed_ns": cache_ns,
                "sqlite_ids_sha256": _digest_json(sqlite_ids),
                "search_ids_sha256": _digest_json(search_ids),
                "cache_ids_sha256": None if cache_ids is None else _digest_json(cache_ids),
                "search_parity": search_parity,
                "cache_parity": cache_parity,
            }
        )
        sqlite_times.append(sqlite_ns)
        search_times.append(search_ns)
    measured = utc_now() if measured_at is None else measured_at
    _parse_utc(measured, "measured_at")
    metrics = {
        "sqlite_p50_ns": _percentile(sqlite_times, 50),
        "sqlite_p95_ns": _percentile(sqlite_times, 95),
        "search_p50_ns": _percentile(search_times, 50),
        "search_p95_ns": _percentile(search_times, 95),
        "cache_p50_ns": None if not cache_times else _percentile(cache_times, 50),
        "cache_p95_ns": None if not cache_times else _percentile(cache_times, 95),
    }
    basis = {
        "schema_version": SHADOW_BENCHMARK_SCHEMA,
        "measured_at": _format_utc(_parse_utc(measured, "measured_at")),
        "sample_count": len(normalized),
        "parity_failures": parity_failures,
        "exact_result_parity": parity_failures == 0,
        "samples": normalized,
        "metrics": metrics,
        "serving_recommendation": (
            "hybrid_projection_eligible_after_operational_review"
            if parity_failures == 0 and metrics["search_p95_ns"] < metrics["sqlite_p95_ns"]
            else "retain_sqlite_serving_path"
        ),
        "authority": {
            "sqlite_remains_canonical": True,
            "search_and_cache_are_rebuildable": True,
            "benchmark_does_not_activate_routing": True,
        },
    }
    return {**basis, "receipt_sha256": _digest_json(basis)}
