"""Literal-loopback Elasticsearch 8 shadow projection runtime.

The canonical corpus remains immutable local SQLite.  This module can create,
populate, refresh, and exhaustively verify only a content-addressed physical
shadow index.  It intentionally has no alias mutation, search-routing, delete,
credential, proxy, redirect, retry, Card, Redis, or Overwind delivery method.

Runtime receipts are append-only observations.  They can make a shadow index
eligible for a separate operator review; they cannot activate serving.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union
from urllib.parse import urlsplit

from .elasticsearch_projection import (
    INDEX_POLICY_SHA256,
    SERVING_ALIAS,
    ElasticsearchProjectionError,
    FullCorpusProjection,
    OneShotElasticsearchProjectionClient,
    ProjectionTransportResponse,
    assess_projection_state,
    build_index_contract,
    validate_full_corpus_projection,
    validate_rebuild_plan,
)
from .events import canonical_json


RUNTIME_RECEIPT_SCHEMA = "hapa.language.elasticsearch-shadow-runtime-receipt.v1"
RUNTIME_STATUS_SCHEMA = "hapa.language.hybrid-projection-status.v1"
ALIAS_REVIEW_SCHEMA = "hapa.language.elasticsearch-alias-promotion-review.v1"
MAX_HTTP_REQUEST_BYTES = 8 * 1024 * 1024
MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_VERIFY_PAGE_SIZE = 500
MAX_RECEIPTS = 4096
MAX_RECEIPT_BYTES = 1024 * 1024

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_REVIEWER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,255}$")
_SHADOW_INDEX = re.compile(
    r"^hapa-language-search-v1-shadow-[0-9a-f]{12}-[0-9a-f]{12}$"
)
_INDEX_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,254}$")


class ElasticsearchRuntimeError(RuntimeError):
    """A shadow-only runtime or receipt operation failed closed."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        request_sent: bool = False,
        outcome_ambiguous: bool = False,
        http_status: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_sent = request_sent
        self.outcome_ambiguous = outcome_ambiguous
        self.http_status = http_status
        self.automatic_retry_safe = not request_sent and not outcome_ambiguous


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_copy(value: Any) -> Any:
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise ElasticsearchRuntimeError(
            "json_invalid", "runtime value is not canonical JSON"
        ) from exc


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ElasticsearchRuntimeError(
            "digest_invalid", "%s must be a lowercase SHA-256" % field
        )
    return value


def _closed(value: Any, fields: Iterable[str], field: str) -> Mapping[str, Any]:
    expected = set(fields)
    if not isinstance(value, Mapping) or set(value) != expected:
        raise ElasticsearchRuntimeError(
            "receipt_invalid", "%s fields are not closed" % field
        )
    return value


def _parse_utc(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ElasticsearchRuntimeError(
            "time_invalid", "%s must be canonical UTC" % field
        )
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ElasticsearchRuntimeError(
            "time_invalid", "%s must be canonical UTC" % field
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ElasticsearchRuntimeError(
            "time_invalid", "%s must be canonical UTC" % field
        )
    return parsed


def _format_utc(value: datetime) -> str:
    normalized = value.astimezone(timezone.utc)
    return normalized.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _loopback_origin(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ElasticsearchRuntimeError(
            "endpoint_invalid", "Elasticsearch endpoint must be a literal loopback origin"
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise ElasticsearchRuntimeError(
            "endpoint_invalid", "Elasticsearch endpoint must be a literal loopback origin"
        ) from None
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1"}
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ElasticsearchRuntimeError(
            "endpoint_invalid", "Elasticsearch endpoint must be a literal loopback origin"
        )
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return "http://%s:%d" % (host, port)


def _timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ElasticsearchRuntimeError("timeout_invalid", "HTTP timeout is invalid")
    result = float(value)
    if not math.isfinite(result) or not 0 < result <= 60:
        raise ElasticsearchRuntimeError("timeout_invalid", "HTTP timeout is invalid")
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class LoopbackElasticsearchHttpTransport:
    """Credential-free, proxy-free, redirect-free bounded HTTP transport.

    The exact origin is fixed at construction.  A caller cannot smuggle a
    second host, credentials, cookies, authorization header, fragment, or
    redirect into an otherwise accepted projection request.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        max_request_bytes: int = MAX_HTTP_REQUEST_BYTES,
        max_response_bytes: int = MAX_HTTP_RESPONSE_BYTES,
    ) -> None:
        self._endpoint = _loopback_origin(endpoint)
        if (
            isinstance(max_request_bytes, bool)
            or not isinstance(max_request_bytes, int)
            or not 1 <= max_request_bytes <= MAX_HTTP_REQUEST_BYTES
            or isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or not 1 <= max_response_bytes <= MAX_HTTP_RESPONSE_BYTES
        ):
            raise ElasticsearchRuntimeError(
                "transport_bound_invalid", "HTTP transport bounds are invalid"
            )
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirect(),
        )

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def __repr__(self) -> str:
        return "LoopbackElasticsearchHttpTransport(endpoint=%r, credentials=<none>)" % (
            self._endpoint,
        )

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> ProjectionTransportResponse:
        if method not in {"GET", "POST", "PUT"}:
            raise ElasticsearchRuntimeError(
                "method_forbidden", "HTTP transport method is not permitted"
            )
        if not isinstance(url, str):
            raise ElasticsearchRuntimeError("url_invalid", "HTTP URL is invalid")
        parsed = urlsplit(url)
        if (
            "%s://%s" % (parsed.scheme, parsed.netloc) != self._endpoint
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not parsed.path.startswith("/")
            or "//" in parsed.path
        ):
            raise ElasticsearchRuntimeError(
                "url_forbidden", "HTTP request left the configured loopback origin"
            )
        if not isinstance(body, bytes) or len(body) > self._max_request_bytes:
            raise ElasticsearchRuntimeError(
                "request_unbounded", "HTTP request body exceeds its bound"
            )
        normalized_headers: Dict[str, str] = {}
        forbidden_headers = {
            "authorization",
            "cookie",
            "host",
            "proxy-authorization",
            "x-api-key",
        }
        if not isinstance(headers, Mapping):
            raise ElasticsearchRuntimeError(
                "headers_invalid", "HTTP headers are invalid"
            )
        for key, value in headers.items():
            if (
                not isinstance(key, str)
                or not isinstance(value, str)
                or key.lower() in forbidden_headers
                or "\r" in key
                or "\n" in key
                or "\r" in value
                or "\n" in value
            ):
                raise ElasticsearchRuntimeError(
                    "headers_forbidden", "HTTP headers contain forbidden authority"
                )
            normalized_headers[key] = value
        timeout = _timeout(timeout_seconds)
        request = urllib.request.Request(
            url,
            data=body if method in {"POST", "PUT"} else None,
            headers=normalized_headers,
            method=method,
        )
        try:
            response = self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        except (OSError, urllib.error.URLError, ValueError) as exc:
            raise ElasticsearchRuntimeError(
                "transport_unavailable",
                "Elasticsearch transport failed after dispatch",
                request_sent=True,
                outcome_ambiguous=True,
            ) from exc
        try:
            raw = response.read(self._max_response_bytes + 1)
            if len(raw) > self._max_response_bytes:
                raise ElasticsearchRuntimeError(
                    "response_unbounded",
                    "Elasticsearch response exceeds its byte bound",
                    request_sent=True,
                    outcome_ambiguous=True,
                    http_status=int(response.status),
                )
            return ProjectionTransportResponse(
                status_code=int(response.status),
                content_type=response.headers.get("Content-Type"),
                body=raw,
            )
        finally:
            response.close()


def _reject_duplicate_members(pairs: Sequence[Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_nonfinite(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _decode_json_response(
    response: Any,
    *,
    allowed_statuses: Sequence[int],
    operation: str,
) -> Dict[str, Any]:
    if (
        not isinstance(response, ProjectionTransportResponse)
        or not isinstance(response.status_code, int)
        or isinstance(response.status_code, bool)
        or response.status_code not in allowed_statuses
        or not isinstance(response.body, bytes)
        or not response.body
        or len(response.body) > MAX_HTTP_RESPONSE_BYTES
        or not isinstance(response.content_type, str)
        or response.content_type.split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        status = response.status_code if isinstance(response, ProjectionTransportResponse) else None
        raise ElasticsearchRuntimeError(
            "response_invalid",
            "%s returned an invalid or rejected response" % operation,
            request_sent=True,
            outcome_ambiguous=status is None or status >= 500,
            http_status=status,
        )
    try:
        value = json.loads(
            response.body.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, TypeError, ValueError):
        raise ElasticsearchRuntimeError(
            "response_invalid",
            "%s returned malformed JSON" % operation,
            request_sent=True,
            outcome_ambiguous=True,
            http_status=response.status_code,
        ) from None
    if not isinstance(value, Mapping):
        raise ElasticsearchRuntimeError(
            "response_invalid",
            "%s returned a non-object JSON value" % operation,
            request_sent=True,
            outcome_ambiguous=True,
            http_status=response.status_code,
        )
    return dict(value)


class ElasticsearchShadowRuntime:
    """Build and verify one exact physical shadow index without cutover."""

    def __init__(
        self,
        *,
        endpoint: str,
        transport: Optional[LoopbackElasticsearchHttpTransport] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._endpoint = _loopback_origin(endpoint)
        self._transport = transport or LoopbackElasticsearchHttpTransport(
            self._endpoint
        )
        if not callable(self._transport):
            raise ElasticsearchRuntimeError(
                "transport_invalid", "Elasticsearch transport is invalid"
            )
        transport_endpoint = getattr(self._transport, "endpoint", self._endpoint)
        if transport_endpoint != self._endpoint:
            raise ElasticsearchRuntimeError(
                "transport_origin_mismatch", "transport uses another endpoint"
            )
        self._timeout = _timeout(timeout_seconds)

    def _exchange(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Mapping[str, Any]] = None,
        allowed_statuses: Sequence[int] = (200,),
        operation: str,
    ) -> Tuple[Dict[str, Any], ProjectionTransportResponse]:
        if path == "/_aliases" or path.endswith("/_alias"):
            raise ElasticsearchRuntimeError(
                "alias_mutation_forbidden", "runtime cannot mutate a serving alias"
            )
        raw = b"" if body is None else canonical_json(body).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "X-Hapa-Projection-Mode": "shadow-unactivated",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = self._transport(
                method,
                self._endpoint + path,
                headers,
                raw,
                self._timeout,
            )
        except ElasticsearchRuntimeError:
            raise
        except Exception:
            raise ElasticsearchRuntimeError(
                "transport_unavailable",
                "%s transport outcome is ambiguous" % operation,
                request_sent=True,
                outcome_ambiguous=True,
            ) from None
        return (
            _decode_json_response(
                response,
                allowed_statuses=allowed_statuses,
                operation=operation,
            ),
            response,
        )

    @staticmethod
    def _preflight_bundle(
        plan: Mapping[str, Any],
        full: FullCorpusProjection,
        contract: Mapping[str, Any],
    ) -> None:
        """Close the plan/full-corpus binding before the first socket call."""

        try:
            assess_projection_state(
                plan,
                {
                    "available": False,
                    "engine_major": None,
                    "policy_sha256": None,
                    "index_contract_sha256": None,
                    "source_snapshot_sha256": None,
                    "content_manifest_sha256": None,
                    "indexed_document_count": 0,
                    "failed_document_count": 0,
                    "alias_target": plan["expected_current_index_name"],
                },
                full_corpus_projection=full,
                index_contract=contract,
            )
        except ElasticsearchProjectionError as exc:
            raise ElasticsearchRuntimeError(
                exc.code,
                "shadow plan and full-corpus closure do not bind",
            ) from exc

    def _refresh(self, physical_index: str) -> Dict[str, Any]:
        value, response = self._exchange(
            "POST",
            "/%s/_refresh" % physical_index,
            operation="shadow refresh",
        )
        shards = value.get("_shards")
        if (
            not isinstance(shards, Mapping)
            or isinstance(shards.get("failed"), bool)
            or not isinstance(shards.get("failed"), int)
            or shards.get("failed") != 0
        ):
            raise ElasticsearchRuntimeError(
                "refresh_partial",
                "shadow refresh reported failed shards",
                request_sent=True,
                outcome_ambiguous=True,
                http_status=response.status_code,
            )
        basis = {
            "http_status": response.status_code,
            "response_sha256": _digest_bytes(response.body),
            "failed_shards": 0,
        }
        return {**basis, "receipt_sha256": _digest_json(basis)}

    def _engine_major(self) -> Tuple[int, str]:
        value, response = self._exchange("GET", "/", operation="engine observation")
        version = value.get("version")
        number = version.get("number") if isinstance(version, Mapping) else None
        if not isinstance(number, str) or re.fullmatch(r"[0-9]+(?:\.[0-9A-Za-z_-]+)+", number) is None:
            raise ElasticsearchRuntimeError(
                "engine_version_invalid", "Elasticsearch version is invalid"
            )
        return int(number.split(".", 1)[0]), _digest_bytes(response.body)

    def _mapping_observation(
        self, physical_index: str, contract: Mapping[str, Any]
    ) -> Tuple[str, str, str]:
        value, response = self._exchange(
            "GET",
            "/%s/_mapping" % physical_index,
            operation="mapping observation",
        )
        index_record = value.get(physical_index)
        mappings = index_record.get("mappings") if isinstance(index_record, Mapping) else None
        exact = isinstance(mappings, Mapping) and canonical_json(mappings) == canonical_json(
            contract["mappings"]
        )
        meta = mappings.get("_meta") if isinstance(mappings, Mapping) else None
        observed_policy = (
            meta.get("policy_sha256")
            if isinstance(meta, Mapping)
            and isinstance(meta.get("policy_sha256"), str)
            else "mapping_policy_unavailable"
        )
        observed_contract = (
            contract["contract_sha256"] if exact else "mapping_contract_drift"
        )
        return observed_policy, observed_contract, _digest_bytes(response.body)

    def _alias_target(self, alias: str) -> Tuple[Optional[str], str]:
        value, response = self._exchange(
            "GET",
            "/_alias/%s" % alias,
            allowed_statuses=(200, 404),
            operation="alias observation",
        )
        if response.status_code == 404:
            return None, _digest_bytes(response.body)
        targets = sorted(
            key
            for key, record in value.items()
            if isinstance(key, str)
            and isinstance(record, Mapping)
            and isinstance(record.get("aliases"), Mapping)
            and alias in record["aliases"]
        )
        if len(targets) == 1:
            return targets[0], _digest_bytes(response.body)
        if not targets:
            return None, _digest_bytes(response.body)
        return "multiple_alias_targets", _digest_bytes(response.body)

    def _scan_manifest(
        self,
        physical_index: str,
        *,
        expected_count: int,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int], str, List[str]]:
        manifest: List[Dict[str, Any]] = []
        language_counts = {language: 0 for language in ("en", "it", "ja", "zh", "vi", "ko")}
        response_digests: List[str] = []
        search_after: Optional[List[str]] = None
        page_count = 0
        maximum_pages = max(1, int(math.ceil(expected_count / MAX_VERIFY_PAGE_SIZE)) + 1)
        while True:
            body: Dict[str, Any] = {
                "_source": [
                    "document_id",
                    "language",
                    "source_snapshot_sha256",
                    "digests.content_sha256",
                    "projection_sha256",
                ],
                "query": {"match_all": {}},
                "size": MAX_VERIFY_PAGE_SIZE,
                "sort": [{"document_id": {"order": "asc"}}],
                "track_total_hits": True,
            }
            if search_after is not None:
                body["search_after"] = search_after
            value, response = self._exchange(
                "POST",
                "/%s/_search" % physical_index,
                body=body,
                operation="shadow manifest scan",
            )
            response_digests.append(_digest_bytes(response.body))
            page_count += 1
            if page_count > maximum_pages:
                raise ElasticsearchRuntimeError(
                    "verification_unbounded", "shadow verification exceeded its page bound"
                )
            hits_record = value.get("hits")
            hits = hits_record.get("hits") if isinstance(hits_record, Mapping) else None
            total = hits_record.get("total") if isinstance(hits_record, Mapping) else None
            total_value = total.get("value") if isinstance(total, Mapping) else total
            if (
                not isinstance(hits, list)
                or isinstance(total_value, bool)
                or not isinstance(total_value, int)
                or total_value < 0
            ):
                raise ElasticsearchRuntimeError(
                    "verification_response_invalid", "shadow search response is invalid"
                )
            for hit in hits:
                source = hit.get("_source") if isinstance(hit, Mapping) else None
                sort = hit.get("sort") if isinstance(hit, Mapping) else None
                digests = source.get("digests") if isinstance(source, Mapping) else None
                document_id = source.get("document_id") if isinstance(source, Mapping) else None
                language = source.get("language") if isinstance(source, Mapping) else None
                snapshot_sha256 = (
                    source.get("source_snapshot_sha256")
                    if isinstance(source, Mapping)
                    else None
                )
                content_sha256 = (
                    digests.get("content_sha256") if isinstance(digests, Mapping) else None
                )
                projection_sha256 = (
                    source.get("projection_sha256") if isinstance(source, Mapping) else None
                )
                if (
                    not isinstance(document_id, str)
                    or not document_id
                    or hit.get("_id") != document_id
                    or hit.get("_index") != physical_index
                    or sort != [document_id]
                    or language not in language_counts
                    or not isinstance(snapshot_sha256, str)
                    or _DIGEST.fullmatch(snapshot_sha256) is None
                    or not isinstance(content_sha256, str)
                    or _DIGEST.fullmatch(content_sha256) is None
                    or not isinstance(projection_sha256, str)
                    or _DIGEST.fullmatch(projection_sha256) is None
                ):
                    raise ElasticsearchRuntimeError(
                        "verification_document_invalid",
                        "shadow verification returned an invalid document identity",
                    )
                if manifest and document_id <= manifest[-1]["document_id"]:
                    raise ElasticsearchRuntimeError(
                        "verification_order_invalid",
                        "shadow verification order or identity uniqueness failed",
                    )
                manifest.append(
                    {
                        "document_id": document_id,
                        "language": language,
                        "content_sha256": content_sha256,
                        "projection_sha256": projection_sha256,
                        "source_snapshot_sha256": snapshot_sha256,
                    }
                )
                language_counts[language] += 1
            if not hits:
                if len(manifest) != total_value:
                    raise ElasticsearchRuntimeError(
                        "verification_count_drift", "shadow hit count drifted during scan"
                    )
                break
            search_after = [manifest[-1]["document_id"]]
            if len(hits) < MAX_VERIFY_PAGE_SIZE:
                if len(manifest) != total_value:
                    raise ElasticsearchRuntimeError(
                        "verification_count_drift", "shadow hit count drifted during scan"
                    )
                break
        return manifest, language_counts, _digest_json(response_digests), response_digests

    def verify(
        self,
        rebuild_plan: Mapping[str, Any],
        full_corpus_projection: FullCorpusProjection,
        *,
        observed_at: Optional[str] = None,
        transport_receipts: Sequence[Mapping[str, Any]] = (),
        refresh_receipt: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        contract = build_index_contract()
        plan = validate_rebuild_plan(rebuild_plan, index_contract=contract)
        full = validate_full_corpus_projection(
            full_corpus_projection,
            index_contract=contract,
        )
        if (
            full.closure["physical_index_name"] != plan["physical_index_name"]
            or full.closure["closure_sha256"] is None
        ):
            raise ElasticsearchRuntimeError(
                "projection_plan_mismatch", "full-corpus closure does not bind the plan"
            )
        self._preflight_bundle(plan, full, contract)
        observed = _format_utc(datetime.now(timezone.utc)) if observed_at is None else observed_at
        _parse_utc(observed, "observed_at")
        physical_index = plan["physical_index_name"]
        engine_major, engine_response_sha256 = self._engine_major()
        observed_policy, observed_contract, mapping_response_sha256 = self._mapping_observation(
            physical_index, contract
        )
        alias_target, alias_response_sha256 = self._alias_target(plan["serving_alias"])
        manifest_with_snapshot, language_counts, scan_responses_sha256, scan_digests = self._scan_manifest(
            physical_index,
            expected_count=full.closure["total_eligible_document_count"],
        )
        snapshot_digests = sorted(
            {item.pop("source_snapshot_sha256") for item in manifest_with_snapshot}
        )
        manifest = manifest_with_snapshot
        manifest_sha256 = _digest_json(manifest)
        snapshot_sha256 = (
            snapshot_digests[0]
            if len(snapshot_digests) == 1
            else "mixed_or_missing_snapshot_digest"
        )
        observation = {
            "available": True,
            "engine_major": engine_major,
            "policy_sha256": observed_policy,
            "index_contract_sha256": observed_contract,
            "source_snapshot_sha256": snapshot_sha256,
            "content_manifest_sha256": manifest_sha256,
            "indexed_document_count": len(manifest),
            "failed_document_count": 0,
            "alias_target": alias_target,
        }
        state = assess_projection_state(
            plan,
            observation,
            full_corpus_projection=full,
            index_contract=contract,
        )
        transport_receipt_sha256s: List[str] = []
        for index, receipt in enumerate(transport_receipts):
            digest = receipt.get("receipt_sha256") if isinstance(receipt, Mapping) else None
            transport_receipt_sha256s.append(
                _digest(digest, "transport_receipts[%d].receipt_sha256" % index)
            )
        refresh_sha256 = None
        if refresh_receipt is not None:
            refresh_sha256 = _digest(
                refresh_receipt.get("receipt_sha256"),
                "refresh_receipt.receipt_sha256",
            )
        evidence = {
            "engine_response_sha256": engine_response_sha256,
            "mapping_response_sha256": mapping_response_sha256,
            "alias_response_sha256": alias_response_sha256,
            "scan_response_count": len(scan_digests),
            "scan_responses_sha256": scan_responses_sha256,
            "transport_receipt_sha256s": transport_receipt_sha256s,
            "refresh_receipt_sha256": refresh_sha256,
        }
        basis = {
            "schema_version": RUNTIME_RECEIPT_SCHEMA,
            "observed_at": observed,
            "endpoint_origin": self._endpoint,
            "status": state["state"],
            "reason": state["reason"],
            "physical_index_name": physical_index,
            "serving_alias": plan["serving_alias"],
            "expected_current_index_name": plan["expected_current_index_name"],
            "source_snapshot_id": plan["source_snapshot_id"],
            "source_snapshot_sha256": plan["source_snapshot_sha256"],
            "rebuild_plan_sha256": plan["plan_sha256"],
            "full_corpus_closure_sha256": full.closure["closure_sha256"],
            "expected_document_count": full.closure["total_eligible_document_count"],
            "observed_document_count": len(manifest),
            "expected_language_counts": _canonical_copy(
                full.closure["eligible_language_counts"]
            ),
            "observed_language_counts": language_counts,
            "observed_manifest_sha256": manifest_sha256,
            "projection_state": state,
            "evidence": evidence,
            "sqlite_remains_canonical": True,
            "projection_role": "rebuildable_multilingual_search_only",
            "serving_activation_performed": False,
            "serving_activation_supported": False,
            "automatic_retry_performed": False,
            "credentials_used": False,
            "network_scope": "literal_loopback_elasticsearch_only",
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
        }
        return {**basis, "receipt_sha256": _digest_json(basis)}

    def build_and_verify(
        self,
        rebuild_plan: Mapping[str, Any],
        full_corpus_projection: FullCorpusProjection,
        *,
        observed_at: Optional[str] = None,
        receipt_store: Optional["ElasticsearchRuntimeReceiptStore"] = None,
    ) -> Dict[str, Any]:
        contract = build_index_contract()
        plan = validate_rebuild_plan(rebuild_plan, index_contract=contract)
        full = validate_full_corpus_projection(
            full_corpus_projection,
            index_contract=contract,
        )
        if full.closure["physical_index_name"] != plan["physical_index_name"]:
            raise ElasticsearchRuntimeError(
                "projection_plan_mismatch", "full-corpus closure does not bind the plan"
            )
        self._preflight_bundle(plan, full, contract)
        receipts: List[Dict[str, Any]] = []
        try:
            receipts.append(
                OneShotElasticsearchProjectionClient(
                    endpoint=self._endpoint,
                    transport=self._transport,
                    timeout_seconds=self._timeout,
                ).create_once(plan, index_contract=contract)
            )
            for batch in full.batches:
                receipts.append(
                    OneShotElasticsearchProjectionClient(
                        endpoint=self._endpoint,
                        transport=self._transport,
                        timeout_seconds=self._timeout,
                    ).bulk_once(batch, index_contract=contract)
                )
        except ElasticsearchProjectionError as exc:
            raise ElasticsearchRuntimeError(
                exc.code,
                "shadow build failed at a closed projection request",
                request_sent=exc.request_sent,
                outcome_ambiguous=exc.outcome_ambiguous,
                http_status=exc.http_status,
            ) from exc
        refresh = self._refresh(plan["physical_index_name"])
        receipt = self.verify(
            plan,
            full,
            observed_at=observed_at,
            transport_receipts=receipts,
            refresh_receipt=refresh,
        )
        if receipt_store is not None:
            receipt_store.append(receipt)
        return receipt


def _validate_projection_state(value: Any) -> Dict[str, Any]:
    fields = {
        "schema_version",
        "state",
        "reason",
        "rebuild_plan_sha256",
        "full_corpus_closure_sha256",
        "corpus_completeness",
        "observation",
        "planned_index_serving",
        "serving_activation_performed",
        "sqlite_remains_canonical",
        "receipt_sha256",
    }
    state = dict(_closed(_canonical_copy(value), fields, "projection_state"))
    basis = {key: item for key, item in state.items() if key != "receipt_sha256"}
    observation = _closed(
        state.get("observation"),
        {
            "available",
            "engine_major",
            "policy_sha256",
            "index_contract_sha256",
            "source_snapshot_sha256",
            "content_manifest_sha256",
            "indexed_document_count",
            "failed_document_count",
            "alias_target",
        },
        "projection_state.observation",
    )
    reasons = {
        "unavailable": "engine_unreachable_or_unobserved",
        "incompatible": "engine_contract_or_activation_incompatible",
        "stale": "source_or_content_digest_stale",
        "partial": "document_set_incomplete_or_failed",
        "ready_unactivated": "exact_full_corpus_shadow_ready_for_operator_review",
    }
    state_name = state.get("state")
    if (
        state.get("schema_version") != "hapa.language.elasticsearch-projection-state.v1"
        or state_name not in reasons
        or state.get("reason") != reasons[state_name]
        or not isinstance(observation.get("available"), bool)
        or isinstance(observation.get("engine_major"), bool)
        or not isinstance(observation.get("engine_major"), int)
        or observation["engine_major"] < 1
        or any(
            not isinstance(observation.get(field), str)
            or not observation[field]
            or len(observation[field]) > 128
            for field in (
                "policy_sha256",
                "index_contract_sha256",
                "source_snapshot_sha256",
                "content_manifest_sha256",
            )
        )
        or any(
            isinstance(observation.get(field), bool)
            or not isinstance(observation.get(field), int)
            or observation[field] < 0
            for field in ("indexed_document_count", "failed_document_count")
        )
        or (
            observation.get("alias_target") is not None
            and (
                not isinstance(observation.get("alias_target"), str)
                or len(observation["alias_target"]) > 255
            )
        )
        or state.get("corpus_completeness")
        != "terminal_inventory_and_all_batches_closed"
        or not isinstance(state.get("planned_index_serving"), bool)
        or state.get("serving_activation_performed") is not False
        or state.get("sqlite_remains_canonical") is not True
        or state.get("receipt_sha256") != _digest_json(basis)
    ):
        raise ElasticsearchRuntimeError(
            "receipt_invalid", "projection state receipt is invalid"
        )
    _digest(state.get("rebuild_plan_sha256"), "projection_state.rebuild_plan_sha256")
    closure = state.get("full_corpus_closure_sha256")
    if closure is not None:
        _digest(closure, "projection_state.full_corpus_closure_sha256")
    return state


def validate_runtime_receipt(value: Any) -> Dict[str, Any]:
    fields = {
        "schema_version",
        "observed_at",
        "endpoint_origin",
        "status",
        "reason",
        "physical_index_name",
        "serving_alias",
        "expected_current_index_name",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "rebuild_plan_sha256",
        "full_corpus_closure_sha256",
        "expected_document_count",
        "observed_document_count",
        "expected_language_counts",
        "observed_language_counts",
        "observed_manifest_sha256",
        "projection_state",
        "evidence",
        "sqlite_remains_canonical",
        "projection_role",
        "serving_activation_performed",
        "serving_activation_supported",
        "automatic_retry_performed",
        "credentials_used",
        "network_scope",
        "lexical_equivalence_claimed",
        "accepted_for_teaching",
        "receipt_sha256",
    }
    receipt = dict(_closed(_canonical_copy(value), fields, "runtime receipt"))
    basis = {key: item for key, item in receipt.items() if key != "receipt_sha256"}
    state = _validate_projection_state(receipt.get("projection_state"))
    observation = state["observation"]
    expected_counts = receipt.get("expected_language_counts")
    observed_counts = receipt.get("observed_language_counts")
    languages = {"en", "it", "ja", "zh", "vi", "ko"}
    evidence = receipt.get("evidence")
    if (
        receipt.get("schema_version") != RUNTIME_RECEIPT_SCHEMA
        or _loopback_origin(receipt.get("endpoint_origin")) != receipt.get("endpoint_origin")
        or receipt.get("status") != state["state"]
        or receipt.get("reason") != state["reason"]
        or receipt.get("serving_alias") != SERVING_ALIAS
        or not isinstance(receipt.get("physical_index_name"), str)
        or _SHADOW_INDEX.fullmatch(receipt["physical_index_name"]) is None
        or (
            receipt.get("expected_current_index_name") is not None
            and (
                not isinstance(receipt.get("expected_current_index_name"), str)
                or _INDEX_NAME.fullmatch(receipt["expected_current_index_name"])
                is None
                or receipt["expected_current_index_name"]
                in {SERVING_ALIAS, receipt["physical_index_name"]}
            )
        )
        or not isinstance(receipt.get("source_snapshot_id"), str)
        or not receipt["source_snapshot_id"]
        or not isinstance(receipt.get("expected_document_count"), int)
        or isinstance(receipt.get("expected_document_count"), bool)
        or receipt["expected_document_count"] < 1
        or not isinstance(receipt.get("observed_document_count"), int)
        or isinstance(receipt.get("observed_document_count"), bool)
        or receipt["observed_document_count"] < 0
        or not isinstance(expected_counts, Mapping)
        or set(expected_counts) != languages
        or not isinstance(observed_counts, Mapping)
        or set(observed_counts) != languages
        or any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in list(expected_counts.values()) + list(observed_counts.values())
        )
        or any(value < 1 for value in expected_counts.values())
        or sum(expected_counts.values()) != receipt["expected_document_count"]
        or sum(observed_counts.values()) != receipt["observed_document_count"]
        or not isinstance(evidence, Mapping)
        or set(evidence)
        != {
            "engine_response_sha256",
            "mapping_response_sha256",
            "alias_response_sha256",
            "scan_response_count",
            "scan_responses_sha256",
            "transport_receipt_sha256s",
            "refresh_receipt_sha256",
        }
        or receipt.get("sqlite_remains_canonical") is not True
        or receipt.get("projection_role") != "rebuildable_multilingual_search_only"
        or receipt.get("serving_activation_performed") is not False
        or receipt.get("serving_activation_supported") is not False
        or receipt.get("automatic_retry_performed") is not False
        or receipt.get("credentials_used") is not False
        or receipt.get("network_scope") != "literal_loopback_elasticsearch_only"
        or receipt.get("lexical_equivalence_claimed") is not False
        or receipt.get("accepted_for_teaching") is not False
        or observation["content_manifest_sha256"]
        != receipt.get("observed_manifest_sha256")
        or observation["indexed_document_count"]
        != receipt.get("observed_document_count")
        or state["planned_index_serving"]
        != (observation["alias_target"] == receipt.get("physical_index_name"))
        or (
            receipt.get("status") == "ready_unactivated"
            and (
                expected_counts != observed_counts
                or observation["source_snapshot_sha256"]
                != receipt.get("source_snapshot_sha256")
                or observation["alias_target"]
                != receipt.get("expected_current_index_name")
            )
        )
        or receipt.get("rebuild_plan_sha256") != state["rebuild_plan_sha256"]
        or receipt.get("full_corpus_closure_sha256")
        != state["full_corpus_closure_sha256"]
        or receipt.get("receipt_sha256") != _digest_json(basis)
    ):
        raise ElasticsearchRuntimeError("receipt_invalid", "runtime receipt is invalid")
    _parse_utc(receipt.get("observed_at"), "observed_at")
    for field in (
        "source_snapshot_sha256",
        "rebuild_plan_sha256",
        "full_corpus_closure_sha256",
        "observed_manifest_sha256",
        "receipt_sha256",
    ):
        _digest(receipt.get(field), field)
    for field in (
        "engine_response_sha256",
        "mapping_response_sha256",
        "alias_response_sha256",
        "scan_responses_sha256",
    ):
        _digest(evidence.get(field), "evidence.%s" % field)
    if (
        isinstance(evidence.get("scan_response_count"), bool)
        or not isinstance(evidence.get("scan_response_count"), int)
        or evidence["scan_response_count"] < 1
        or not isinstance(evidence.get("transport_receipt_sha256s"), list)
    ):
        raise ElasticsearchRuntimeError("receipt_invalid", "runtime evidence is invalid")
    for index, item in enumerate(evidence["transport_receipt_sha256s"]):
        _digest(item, "evidence.transport_receipt_sha256s[%d]" % index)
    if evidence.get("refresh_receipt_sha256") is not None:
        _digest(evidence["refresh_receipt_sha256"], "evidence.refresh_receipt_sha256")
    return receipt


def build_alias_promotion_review(
    rebuild_plan: Mapping[str, Any],
    runtime_receipt: Mapping[str, Any],
    *,
    reviewer_id: str,
    reviewed_at: str,
    decision: str,
    backup_receipt_sha256: Optional[str] = None,
    benchmark_receipt_sha256: Optional[str] = None,
    reason_code: str = "operator_review",
) -> Dict[str, Any]:
    """Create a review record that cannot itself execute the alias request."""

    plan = validate_rebuild_plan(rebuild_plan)
    runtime = validate_runtime_receipt(runtime_receipt)
    if not isinstance(reviewer_id, str) or _REVIEWER.fullmatch(reviewer_id) is None:
        raise ElasticsearchRuntimeError("reviewer_invalid", "reviewer identity is invalid")
    _parse_utc(reviewed_at, "reviewed_at")
    if decision not in {"approve", "reject"}:
        raise ElasticsearchRuntimeError("decision_invalid", "review decision is invalid")
    if not isinstance(reason_code, str) or _REVIEWER.fullmatch(reason_code) is None:
        raise ElasticsearchRuntimeError("reason_invalid", "review reason is invalid")
    if (
        runtime["rebuild_plan_sha256"] != plan["plan_sha256"]
        or runtime["physical_index_name"] != plan["physical_index_name"]
        or runtime["serving_activation_performed"] is not False
    ):
        raise ElasticsearchRuntimeError(
            "review_binding_invalid", "runtime receipt does not bind the alias plan"
        )
    approved = decision == "approve"
    if approved:
        if (
            runtime["status"] != "ready_unactivated"
            or runtime["projection_state"]["planned_index_serving"] is not False
            or runtime["projection_state"]["corpus_completeness"]
            != "terminal_inventory_and_all_batches_closed"
        ):
            raise ElasticsearchRuntimeError(
                "promotion_not_ready", "shadow projection is not eligible for review approval"
            )
        _digest(backup_receipt_sha256, "backup_receipt_sha256")
        _digest(benchmark_receipt_sha256, "benchmark_receipt_sha256")
    elif backup_receipt_sha256 is not None:
        _digest(backup_receipt_sha256, "backup_receipt_sha256")
    if benchmark_receipt_sha256 is not None:
        _digest(benchmark_receipt_sha256, "benchmark_receipt_sha256")
    basis = {
        "schema_version": ALIAS_REVIEW_SCHEMA,
        "decision": decision,
        "reason_code": reason_code,
        "reviewer_id": reviewer_id,
        "reviewed_at": reviewed_at,
        "rebuild_plan_sha256": plan["plan_sha256"],
        "runtime_receipt_sha256": runtime["receipt_sha256"],
        "full_corpus_closure_sha256": runtime["full_corpus_closure_sha256"],
        "backup_receipt_sha256": backup_receipt_sha256,
        "benchmark_receipt_sha256": benchmark_receipt_sha256,
        "expected_current_index_name": plan["expected_current_index_name"],
        "target_physical_index_name": plan["physical_index_name"],
        "serving_alias": plan["serving_alias"],
        "cutover_body_sha256": plan["atomic_alias_cutover"]["body_sha256"],
        "review_approved": approved,
        "execution_supported": False,
        "execution_performed": False,
        "separate_cas_executor_required": True,
        "automatic_execution_forbidden": True,
        "sqlite_remains_canonical": True,
        "review_does_not_change_card_truth": True,
        "accepted_for_teaching": False,
    }
    return {**basis, "review_sha256": _digest_json(basis)}


def _state_root(value: Union[str, Path], *, create: bool) -> Path:
    requested = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    if requested == Path(os.path.sep) or requested.is_symlink():
        raise ElasticsearchRuntimeError("state_root_unsafe", "state root is unsafe")
    if create:
        requested.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not requested.exists():
        return requested
    details = requested.lstat()
    if (
        not stat.S_ISDIR(details.st_mode)
        or requested.is_symlink()
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise ElasticsearchRuntimeError("state_root_unsafe", "state root is unsafe")
    return Path(os.path.realpath(str(requested)))


def _owned_private_directory(path: Path, *, create: bool) -> Optional[Path]:
    try:
        details = path.lstat()
    except FileNotFoundError:
        if not create:
            return None
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        details = path.lstat()
    if (
        not stat.S_ISDIR(details.st_mode)
        or stat.S_ISLNK(details.st_mode)
        or details.st_mode & 0o077
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise ElasticsearchRuntimeError(
            "receipt_store_unsafe", "runtime receipt store is unsafe"
        )
    return path


def _receipt_root(state_root: Path, *, create: bool) -> Path:
    current = state_root
    missing = False
    for name in ("hybrid-projections", "elasticsearch", "receipts"):
        current = current / name
        if missing:
            if create:
                _owned_private_directory(current, create=True)
            continue
        verified = _owned_private_directory(current, create=create)
        if verified is None:
            missing = True
    return current


def _read_private_receipt(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise ElasticsearchRuntimeError(
            "receipt_file_unsafe", "runtime receipt file is unsafe"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_mode & 0o077
            or before.st_size < 1
            or before.st_size > MAX_RECEIPT_BYTES
            or (hasattr(os, "geteuid") and before.st_uid != os.geteuid())
        ):
            raise ElasticsearchRuntimeError(
                "receipt_file_unsafe", "runtime receipt file is unsafe"
            )
        chunks: List[bytes] = []
        remaining = MAX_RECEIPT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            len(raw) > MAX_RECEIPT_BYTES
            or before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ElasticsearchRuntimeError(
                "receipt_file_unsafe", "runtime receipt file changed during read"
            )
        return raw
    finally:
        os.close(descriptor)


class ElasticsearchRuntimeReceiptStore:
    """Append-only owner-private storage for verified runtime observations."""

    def __init__(self, state_root: Union[str, Path], *, create: bool = False) -> None:
        self.state_root = _state_root(state_root, create=create)
        self.root = _receipt_root(self.state_root, create=create)

    def append(self, receipt: Mapping[str, Any]) -> Path:
        normalized = validate_runtime_receipt(receipt)
        self.root = _receipt_root(self.state_root, create=True)
        path = self.root / (normalized["receipt_sha256"] + ".json")
        raw = (canonical_json(normalized) + "\n").encode("utf-8")
        try:
            descriptor = os.open(
                str(path),
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            if _read_private_receipt(path) != raw:
                raise ElasticsearchRuntimeError(
                    "receipt_conflict", "runtime receipt path conflicts"
                )
            return path
        try:
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written < 1:
                    raise ElasticsearchRuntimeError(
                        "receipt_write_failed", "runtime receipt write failed"
                    )
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        directory = os.open(
            str(self.root),
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return path

    def receipts(self) -> Tuple[List[Dict[str, Any]], int]:
        self.root = _receipt_root(self.state_root, create=False)
        if not self.root.exists():
            return [], 0
        entries = sorted(self.root.iterdir(), key=lambda item: item.name)
        if len(entries) > MAX_RECEIPTS:
            raise ElasticsearchRuntimeError(
                "receipt_store_unbounded", "runtime receipt inventory exceeds its bound"
            )
        valid: List[Dict[str, Any]] = []
        invalid = 0
        for path in entries:
            if not path.name.endswith(".json"):
                invalid += 1
                continue
            try:
                value = json.loads(_read_private_receipt(path).decode("utf-8"))
                receipt = validate_runtime_receipt(value)
                if path.name != receipt["receipt_sha256"] + ".json":
                    raise ElasticsearchRuntimeError(
                        "receipt_invalid", "runtime receipt filename drifted"
                    )
            except (OSError, UnicodeError, ValueError, ElasticsearchRuntimeError):
                invalid += 1
                continue
            valid.append(receipt)
        valid.sort(key=lambda item: (item["observed_at"], item["receipt_sha256"]))
        return valid, invalid


def project_hybrid_runtime_status(state_root: Union[str, Path]) -> Dict[str, Any]:
    """Read append-only hybrid truth without touching sockets or mutable state."""

    store = ElasticsearchRuntimeReceiptStore(state_root, create=False)
    receipts, invalid_count = store.receipts()
    latest = receipts[-1] if receipts else None
    elasticsearch = {
        "status": "not_built" if latest is None else latest["status"],
        "reason": (
            "no_verified_runtime_receipt"
            if latest is None
            else latest["reason"]
        ),
        "endpoint_origin": None if latest is None else latest["endpoint_origin"],
        "physical_index_name": (
            None if latest is None else latest["physical_index_name"]
        ),
        "serving_alias": SERVING_ALIAS,
        "expected_document_count": (
            None if latest is None else latest["expected_document_count"]
        ),
        "observed_document_count": (
            None if latest is None else latest["observed_document_count"]
        ),
        "observed_at": None if latest is None else latest["observed_at"],
        "runtime_receipt_sha256": (
            None if latest is None else latest["receipt_sha256"]
        ),
        "verified_receipt_count": len(receipts),
        "invalid_receipt_count": invalid_count,
        "shadow_only": True,
        "serving_activation_performed": False,
        "serving_activation_supported": False,
    }
    truth_status = (
        "quarantined_receipt_inventory"
        if invalid_count
        else elasticsearch["status"]
    )
    basis = {
        "ok": invalid_count == 0,
        "schema_version": RUNTIME_STATUS_SCHEMA,
        "truth_status": truth_status,
        "authority": {
            "canonical_store": "hapa_language_sqlite",
            "immutable_source_artifacts": "canonical_recovery_inputs",
            "active_read_fallback": "hapa_language_sqlite",
        },
        "elasticsearch": elasticsearch,
        "redis": {
            "status": "bounded_contract_only_socket_transport_not_wired",
            "authority": False,
            "loss_behavior": "cold_start_recompute_from_sqlite",
        },
        "overwind": {
            "status": "reviewed_card_events_only_live_delivery_not_wired",
            "corpus_store": False,
            "review_required": True,
            "durability_does_not_imply_teaching_acceptance": True,
        },
        "read_only": True,
        "network_used": False,
        "state_mutated": False,
        "alias_activation_performed": False,
        "sqlite_remains_canonical": True,
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }
    return {**basis, "status_sha256": _digest_json(basis)}


__all__ = [
    "ALIAS_REVIEW_SCHEMA",
    "MAX_HTTP_REQUEST_BYTES",
    "MAX_HTTP_RESPONSE_BYTES",
    "RUNTIME_RECEIPT_SCHEMA",
    "RUNTIME_STATUS_SCHEMA",
    "ElasticsearchRuntimeError",
    "ElasticsearchRuntimeReceiptStore",
    "ElasticsearchShadowRuntime",
    "LoopbackElasticsearchHttpTransport",
    "build_alias_promotion_review",
    "project_hybrid_runtime_status",
    "validate_runtime_receipt",
]
