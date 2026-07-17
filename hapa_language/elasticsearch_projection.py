"""Deterministic, non-authoritative Elasticsearch projection contracts.

SQLite remains the canonical Hapa Language corpus. This module defines a
bounded Elasticsearch 8 projection for English, Italian, Japanese, Chinese,
Vietnamese, and Korean, plus receipts for rebuilding it. It deliberately does
not expose an alias-activation transport: the atomic cutover is a reviewed
operator plan, never an effect of the projection client in this module.

The transport boundary is dependency-injected, literal-loopback-only, and
one-shot. It has no credential parameter and performs no implicit socket I/O.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .events import canonical_json
from .hybrid_storage import HybridStorageError, validate_search_document


INDEX_POLICY_SCHEMA = "hapa.language.elasticsearch-index-policy.v1"
INDEX_CONTRACT_SCHEMA = "hapa.language.elasticsearch-index-contract.v1"
INDEX_DOCUMENT_SCHEMA = "hapa.language.elasticsearch-index-document.v1"
BULK_RECEIPT_SCHEMA = "hapa.language.elasticsearch-bulk-receipt.v1"
REBUILD_PLAN_SCHEMA = "hapa.language.elasticsearch-rebuild-plan.v1"
ELIGIBLE_INVENTORY_SCHEMA = (
    "hapa.language.elasticsearch-eligible-inventory-receipt.v1"
)
FULL_CORPUS_CLOSURE_SCHEMA = (
    "hapa.language.elasticsearch-full-corpus-batch-closure.v1"
)
STATE_RECEIPT_SCHEMA = "hapa.language.elasticsearch-projection-state.v1"
TRANSPORT_RECEIPT_SCHEMA = "hapa.language.elasticsearch-transport-receipt.v1"

SUPPORTED_LANGUAGES: Tuple[str, ...] = ("en", "it", "ja", "zh", "vi", "ko")
SUPPORTED_ENGINE_MAJORS: Tuple[int, ...] = (8,)
SERVING_ALIAS = "hapa-language-search"

MAX_DOCUMENTS_PER_BULK = 500
MAX_BATCHES_PER_FULL_CORPUS = 100_000
MAX_ELIGIBLE_DOCUMENTS = 1_000_000_000
MAX_TRANSLITERATIONS_PER_DOCUMENT = 32
MAX_TEXT_BYTES = 16 * 1024
MAX_BULK_BYTES = 8 * 1024 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_INDEX_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+/-]{0,255}$")


class ElasticsearchProjectionError(RuntimeError):
    """A closed projection or one-shot delivery failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        state: str = "incompatible",
        request_sent: bool = False,
        outcome_ambiguous: bool = False,
        http_status: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.state = state
        self.request_sent = request_sent
        self.outcome_ambiguous = outcome_ambiguous
        self.http_status = http_status
        self.automatic_retry_safe = not request_sent and not outcome_ambiguous


@dataclass(frozen=True)
class BulkProjection:
    """A deterministic NDJSON body and its content-bound request receipt."""

    body: bytes
    receipt: Dict[str, Any]


@dataclass(frozen=True)
class FullCorpusProjection:
    """All bounded bodies plus their independently closed corpus inventory."""

    batches: Tuple[BulkProjection, ...]
    closure: Dict[str, Any]


@dataclass(frozen=True)
class ProjectionTransportResponse:
    """The only response surface accepted from an injected transport."""

    status_code: int
    content_type: Optional[str]
    body: bytes


ProjectionTransport = Callable[
    [str, str, Mapping[str, str], bytes, float], ProjectionTransportResponse
]


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _copy_json(value: Any) -> Any:
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise ElasticsearchProjectionError(
            "projection value is not canonical JSON",
            code="json_invalid",
        ) from exc


def _text(value: Any, field: str, *, maximum: int = MAX_TEXT_BYTES) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > maximum
    ):
        raise ElasticsearchProjectionError(
            "%s is outside its text bound" % field,
            code="field_invalid",
        )
    return value


def _identifier(value: Any, field: str) -> str:
    result = _text(value, field, maximum=256)
    if _IDENTIFIER.fullmatch(result) is None:
        raise ElasticsearchProjectionError(
            "%s is not a bounded identifier" % field,
            code="field_invalid",
        )
    return result


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ElasticsearchProjectionError(
            "%s must be a lowercase sha256" % field,
            code="digest_invalid",
        )
    return value


def _index_name(value: Any, field: str) -> str:
    if (
        not isinstance(value, str)
        or _INDEX_NAME.fullmatch(value) is None
        or value.startswith(("_", "."))
        or value in {".", ".."}
    ):
        raise ElasticsearchProjectionError(
            "%s is not a safe Elasticsearch index name" % field,
            code="index_invalid",
        )
    return value


def _shadow_index_name(value: Any, field: str) -> str:
    result = _index_name(value, field)
    if not result.startswith("hapa-language-search-v1-shadow-"):
        raise ElasticsearchProjectionError(
            "%s is outside the shadow physical-index namespace" % field,
            code="index_invalid",
        )
    return result


def _closed(value: Any, fields: set[str], field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ElasticsearchProjectionError(
            "%s fields are not closed" % field,
            code="contract_invalid",
        )
    return value


def _search_fields_mapping() -> Dict[str, Any]:
    return {
        "dynamic": "strict",
        "properties": {
            language: {"type": "text", "analyzer": "hapa_%s" % language}
            for language in SUPPORTED_LANGUAGES
        },
    }


_INDEX_POLICY: Dict[str, Any] = {
    "schema_version": INDEX_POLICY_SCHEMA,
    "engine": "elasticsearch",
    "supported_engine_majors": list(SUPPORTED_ENGINE_MAJORS),
    "supported_languages": list(SUPPORTED_LANGUAGES),
    "authority": {
        "canonical_store": "hapa_language_sqlite",
        "projection_role": "rebuildable_multilingual_search_only",
        "serving_activation_requires_review": True,
    },
    "eligibility": {
        "numeric_namespace": 0,
        "namespace_status": "verified_main",
        "corpus_eligibility": "eligible_namespace_zero",
        "rights_status": "verified_local_sources",
        "redistribution_allowed": True,
        "source_observation_only": True,
        "accepted_for_teaching": False,
    },
    "form_preservation": {
        "raw_utf8": "keyword_unmodified",
        "nfc": "separate_caller_verified_keyword",
        "diacritics": "retained_no_ascii_folding",
        "width": "raw_and_nfc_keywords_retained; cjk_width_only_in_search_derivative",
        "transliteration": "explicit_direct_source_form_only_no_pivot",
    },
    "analysis_components": {
        "required_plugins": [],
        "component_origin": "elasticsearch_8_builtin_only",
        "tokenizers": ["standard"],
        "token_filters": ["lowercase", "cjk_width", "cjk_bigram"],
        "optional_language_plugins": [],
    },
}
INDEX_POLICY_SHA256 = _digest_json(_INDEX_POLICY)


def build_index_contract() -> Dict[str, Any]:
    """Return the exact plugin-free Elasticsearch 8 index contract."""

    analyzers: Dict[str, Any] = {
        "hapa_en": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase"],
        },
        "hapa_it": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase"],
        },
        "hapa_vi": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase"],
        },
        "hapa_ja": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["cjk_width", "lowercase", "hapa_cjk_bigram"],
        },
        "hapa_zh": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["cjk_width", "lowercase", "hapa_cjk_bigram"],
        },
        "hapa_ko": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["cjk_width", "lowercase", "hapa_cjk_bigram"],
        },
        "hapa_transliteration": {
            "type": "custom",
            "tokenizer": "standard",
            "filter": ["lowercase"],
        },
    }
    keyword = {"type": "keyword", "index": True, "doc_values": True}
    not_indexed_keyword = {"type": "keyword", "index": False, "doc_values": False}
    mappings: Dict[str, Any] = {
        "dynamic": "strict",
        "_meta": {
            "schema_version": INDEX_CONTRACT_SCHEMA,
            "policy_sha256": INDEX_POLICY_SHA256,
            "canonical_store": "hapa_language_sqlite",
            "required_plugins": [],
        },
        "properties": {
            "schema_version": not_indexed_keyword,
            "document_id": keyword,
            "language": keyword,
            "source_snapshot_id": keyword,
            "source_snapshot_sha256": keyword,
            "display_raw": keyword,
            "display_nfc": keyword,
            "search_fields": _search_fields_mapping(),
            "aliases": {
                "type": "nested",
                "dynamic": "strict",
                "properties": {
                    "alias_kind": keyword,
                    "raw": keyword,
                    "nfc": keyword,
                    "search_fields": _search_fields_mapping(),
                },
            },
            "transliterations": {
                "type": "nested",
                "dynamic": "strict",
                "properties": {
                    "language": keyword,
                    "script": keyword,
                    "system": keyword,
                    "raw": keyword,
                    "nfc": keyword,
                    "analyzed": {
                        "type": "text",
                        "analyzer": "hapa_transliteration",
                    },
                    "source_sha256": keyword,
                    "explicit": {"type": "boolean"},
                    "pivot_language": keyword,
                    "derivation": keyword,
                },
            },
            "rights": {
                "dynamic": "strict",
                "properties": {
                    "status": keyword,
                    "license_identifier": keyword,
                    "license_sha256": keyword,
                    "redistribution_allowed": {"type": "boolean"},
                },
            },
            "truth": {
                "dynamic": "strict",
                "properties": {
                    "numeric_namespace": {"type": "integer"},
                    "namespace_status": keyword,
                    "eligibility": keyword,
                    "source_observation_only": {"type": "boolean"},
                    "lexical_equivalence_claimed": {"type": "boolean"},
                    "accepted_for_teaching": {"type": "boolean"},
                    "canonical_store": keyword,
                    "projection_role": keyword,
                },
            },
            "digests": {
                "dynamic": "strict",
                "properties": {
                    "policy_sha256": keyword,
                    "index_contract_sha256": keyword,
                    "source_projection_sha256": keyword,
                    "content_sha256": keyword,
                },
            },
            "projection_sha256": keyword,
        },
    }
    basis = {
        "schema_version": INDEX_CONTRACT_SCHEMA,
        "policy": _copy_json(_INDEX_POLICY),
        "settings": {
            "index": {
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "refresh_interval": "-1",
                "mapping.total_fields.limit": 256,
            },
            "analysis": {
                "filter": {
                    "hapa_cjk_bigram": {
                        "type": "cjk_bigram",
                        "output_unigrams": True,
                    }
                },
                "analyzer": analyzers,
            },
        },
        "mappings": mappings,
    }
    return {**basis, "contract_sha256": _digest_json(basis)}


def _validated_contract(value: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    expected = build_index_contract()
    if value is None:
        return expected
    candidate = _copy_json(value)
    if canonical_json(candidate) != canonical_json(expected):
        raise ElasticsearchProjectionError(
            "Elasticsearch index contract drifted from the supported version",
            code="contract_drift",
        )
    return candidate


def _validated_rights(value: Any) -> Dict[str, Any]:
    fields = {
        "status",
        "license_identifier",
        "license_sha256",
        "redistribution_allowed",
    }
    rights = _closed(value, fields, "rights")
    normalized = {
        "status": _text(rights.get("status"), "rights.status", maximum=64),
        "license_identifier": _text(
            rights.get("license_identifier"), "rights.license_identifier", maximum=512
        ),
        "license_sha256": _digest(
            rights.get("license_sha256"), "rights.license_sha256"
        ),
        "redistribution_allowed": rights.get("redistribution_allowed"),
    }
    if (
        normalized["status"] != "verified_local_sources"
        or normalized["redistribution_allowed"] is not True
    ):
        raise ElasticsearchProjectionError(
            "search projection requires locally verified redistributable source rights",
            code="search_ineligible",
        )
    return normalized


def _validated_transliterations(
    values: Any,
    *,
    language: str,
) -> list[Dict[str, Any]]:
    if (
        not isinstance(values, Sequence)
        or isinstance(values, (str, bytes, bytearray))
        or len(values) > MAX_TRANSLITERATIONS_PER_DOCUMENT
    ):
        raise ElasticsearchProjectionError(
            "transliterations are not a bounded sequence",
            code="transliterations_unbounded",
        )
    fields = {
        "language",
        "script",
        "system",
        "raw_text",
        "nfc_text",
        "source_sha256",
        "explicit",
        "pivot_language",
    }
    normalized: list[Dict[str, Any]] = []
    seen = set()
    for index, value in enumerate(values):
        item = _closed(value, fields, "transliterations[%d]" % index)
        raw = _text(item.get("raw_text"), "transliterations[%d].raw_text" % index)
        nfc = _text(item.get("nfc_text"), "transliterations[%d].nfc_text" % index)
        projected = {
            "language": _text(
                item.get("language"),
                "transliterations[%d].language" % index,
                maximum=16,
            ).lower(),
            "script": _identifier(
                item.get("script"), "transliterations[%d].script" % index
            ),
            "system": _identifier(
                item.get("system"), "transliterations[%d].system" % index
            ),
            "raw": raw,
            "nfc": nfc,
            "analyzed": nfc,
            "source_sha256": _digest(
                item.get("source_sha256"),
                "transliterations[%d].source_sha256" % index,
            ),
            "explicit": item.get("explicit"),
            "pivot_language": item.get("pivot_language"),
            "derivation": "direct_explicit_from_source_form",
        }
        if (
            projected["language"] != language
            or projected["explicit"] is not True
            or projected["pivot_language"] is not None
            or unicodedata.normalize("NFC", raw) != nfc
        ):
            raise ElasticsearchProjectionError(
                "transliteration must be explicit, direct, NFC-bound, and have no pivot",
                code="transliteration_invalid",
            )
        identity = canonical_json(projected)
        if identity in seen:
            raise ElasticsearchProjectionError(
                "transliterations must be unique",
                code="transliteration_duplicate",
            )
        seen.add(identity)
        normalized.append(projected)
    normalized.sort(
        key=lambda item: (
            item["system"],
            item["script"],
            item["nfc"],
            item["raw"],
            item["source_sha256"],
        )
    )
    return normalized


def _content_basis(document: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: _copy_json(document[key])
        for key in (
            "document_id",
            "language",
            "source_snapshot_id",
            "source_snapshot_sha256",
            "display_raw",
            "display_nfc",
            "search_fields",
            "aliases",
            "transliterations",
            "rights",
            "truth",
        )
    }


def build_index_document(
    search_document: Mapping[str, Any],
    *,
    namespace: int,
    eligibility: str,
    rights: Mapping[str, Any],
    transliterations: Sequence[Mapping[str, Any]] = (),
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Bind an eligible SQLite search document to the exact index policy."""

    contract = _validated_contract(index_contract)
    try:
        source = validate_search_document(search_document)
    except HybridStorageError as exc:
        raise ElasticsearchProjectionError(
            "source search document failed its canonical validation",
            code="source_document_invalid",
        ) from exc
    language = source["language"]
    if language not in SUPPORTED_LANGUAGES:
        raise ElasticsearchProjectionError(
            "source language is outside the six-language projection",
            code="language_unsupported",
        )
    if (
        isinstance(namespace, bool)
        or namespace != 0
        or eligibility != "eligible_namespace_zero"
        or source["eligibility"] != "canonical_namespace_zero_search_only"
    ):
        raise ElasticsearchProjectionError(
            "only verified namespace-zero rows are search eligible",
            code="search_ineligible",
        )
    projected_rights = _validated_rights(rights)
    projected_transliterations = _validated_transliterations(
        transliterations,
        language=language,
    )
    explicit_raw = {item["raw"] for item in projected_transliterations}
    aliases: list[Dict[str, Any]] = []
    for alias in source["aliases"]:
        if (
            alias["alias_kind"] == "transliteration"
            and alias["alias_text"] not in explicit_raw
        ):
            raise ElasticsearchProjectionError(
                "transliteration aliases require direct explicit provenance",
                code="transliteration_provenance_missing",
            )
        aliases.append(
            {
                "alias_kind": alias["alias_kind"],
                "raw": alias["alias_text"],
                "nfc": alias["alias_nfc"],
                "search_fields": {language: alias["alias_nfc"]},
            }
        )
    aliases.sort(
        key=lambda item: (
            item["nfc"],
            item["alias_kind"],
            item["raw"],
        )
    )
    truth = {
        "numeric_namespace": 0,
        "namespace_status": "verified_main",
        "eligibility": "eligible_namespace_zero",
        "source_observation_only": True,
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
        "canonical_store": "hapa_language_sqlite",
        "projection_role": "rebuildable_multilingual_search_only",
    }
    content = {
        "document_id": source["document_id"],
        "language": language,
        "source_snapshot_id": source["source_snapshot_id"],
        "source_snapshot_sha256": source["source_snapshot_sha256"],
        "display_raw": source["display_text"],
        "display_nfc": source["nfc_text"],
        "search_fields": {language: source["nfc_text"]},
        "aliases": aliases,
        "transliterations": projected_transliterations,
        "rights": projected_rights,
        "truth": truth,
    }
    content_sha256 = _digest_json(content)
    basis = {
        "schema_version": INDEX_DOCUMENT_SCHEMA,
        **content,
        "digests": {
            "policy_sha256": INDEX_POLICY_SHA256,
            "index_contract_sha256": contract["contract_sha256"],
            "source_projection_sha256": source["projection_sha256"],
            "content_sha256": content_sha256,
        },
    }
    return {**basis, "projection_sha256": _digest_json(basis)}


def validate_index_document(
    value: Any,
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate exact form, truth, policy, and content bindings."""

    contract = _validated_contract(index_contract)
    fields = {
        "schema_version",
        "document_id",
        "language",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "display_raw",
        "display_nfc",
        "search_fields",
        "aliases",
        "transliterations",
        "rights",
        "truth",
        "digests",
        "projection_sha256",
    }
    document = dict(_closed(_copy_json(value), fields, "index document"))
    if document.get("schema_version") != INDEX_DOCUMENT_SCHEMA:
        raise ElasticsearchProjectionError(
            "index document schema is incompatible",
            code="document_invalid",
        )
    language = _text(document.get("language"), "language", maximum=16).lower()
    if language not in SUPPORTED_LANGUAGES:
        raise ElasticsearchProjectionError(
            "index document language is unsupported",
            code="document_invalid",
        )
    raw = _text(document.get("display_raw"), "display_raw")
    nfc = _text(document.get("display_nfc"), "display_nfc")
    if unicodedata.normalize("NFC", raw) != nfc:
        raise ElasticsearchProjectionError(
            "display form is not exactly NFC-bound",
            code="document_invalid",
        )
    if document.get("search_fields") != {language: nfc}:
        raise ElasticsearchProjectionError(
            "language search field is not exact",
            code="document_invalid",
        )
    _text(document.get("document_id"), "document_id", maximum=512)
    _text(document.get("source_snapshot_id"), "source_snapshot_id", maximum=512)
    _digest(document.get("source_snapshot_sha256"), "source_snapshot_sha256")
    rights = _validated_rights(document.get("rights"))
    if rights != document.get("rights"):
        raise ElasticsearchProjectionError(
            "rights record is not canonical",
            code="document_invalid",
        )
    truth = _closed(
        document.get("truth"),
        {
            "numeric_namespace",
            "namespace_status",
            "eligibility",
            "source_observation_only",
            "lexical_equivalence_claimed",
            "accepted_for_teaching",
            "canonical_store",
            "projection_role",
        },
        "truth",
    )
    expected_truth = {
        "numeric_namespace": 0,
        "namespace_status": "verified_main",
        "eligibility": "eligible_namespace_zero",
        "source_observation_only": True,
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
        "canonical_store": "hapa_language_sqlite",
        "projection_role": "rebuildable_multilingual_search_only",
    }
    if truth != expected_truth:
        raise ElasticsearchProjectionError(
            "index document truth boundary is invalid",
            code="document_invalid",
        )
    aliases = document.get("aliases")
    if not isinstance(aliases, list) or len(aliases) > 64:
        raise ElasticsearchProjectionError(
            "index aliases are unbounded",
            code="document_invalid",
        )
    normalized_aliases: list[Dict[str, Any]] = []
    for index, item in enumerate(aliases):
        alias = _closed(
            item,
            {"alias_kind", "raw", "nfc", "search_fields"},
            "aliases[%d]" % index,
        )
        alias_raw = _text(alias.get("raw"), "aliases[%d].raw" % index)
        alias_nfc = _text(alias.get("nfc"), "aliases[%d].nfc" % index)
        alias_kind = _text(
            alias.get("alias_kind"),
            "aliases[%d].alias_kind" % index,
            maximum=64,
        )
        if (
            unicodedata.normalize("NFC", alias_raw) != alias_nfc
            or alias.get("search_fields") != {language: alias_nfc}
        ):
            raise ElasticsearchProjectionError(
                "index alias form is invalid",
                code="document_invalid",
            )
        normalized_aliases.append(dict(alias))
    if normalized_aliases != sorted(
        normalized_aliases,
        key=lambda item: (item["nfc"], item["alias_kind"], item["raw"]),
    ):
        raise ElasticsearchProjectionError(
            "index aliases are not canonical",
            code="document_invalid",
        )
    transliterations = document.get("transliterations")
    if (
        not isinstance(transliterations, list)
        or len(transliterations) > MAX_TRANSLITERATIONS_PER_DOCUMENT
    ):
        raise ElasticsearchProjectionError(
            "index transliterations are unbounded",
            code="document_invalid",
        )
    transliteration_fields = {
        "language",
        "script",
        "system",
        "raw",
        "nfc",
        "analyzed",
        "source_sha256",
        "explicit",
        "pivot_language",
        "derivation",
    }
    transliteration_identities = []
    for index, item in enumerate(transliterations):
        transliteration = _closed(
            item,
            transliteration_fields,
            "transliterations[%d]" % index,
        )
        item_raw = _text(
            transliteration.get("raw"), "transliterations[%d].raw" % index
        )
        item_nfc = _text(
            transliteration.get("nfc"), "transliterations[%d].nfc" % index
        )
        if (
            transliteration.get("language") != language
            or transliteration.get("explicit") is not True
            or transliteration.get("pivot_language") is not None
            or transliteration.get("derivation")
            != "direct_explicit_from_source_form"
            or transliteration.get("analyzed") != item_nfc
            or unicodedata.normalize("NFC", item_raw) != item_nfc
        ):
            raise ElasticsearchProjectionError(
                "index transliteration is not an explicit direct form",
                code="document_invalid",
            )
        _identifier(
            transliteration.get("script"),
            "transliterations[%d].script" % index,
        )
        _identifier(
            transliteration.get("system"),
            "transliterations[%d].system" % index,
        )
        _digest(
            transliteration.get("source_sha256"),
            "transliterations[%d].source_sha256" % index,
        )
        transliteration_identities.append(dict(transliteration))
    if (
        transliteration_identities
        != sorted(
            transliteration_identities,
            key=lambda item: (
                item["system"],
                item["script"],
                item["nfc"],
                item["raw"],
                item["source_sha256"],
            ),
        )
        or len({canonical_json(item) for item in transliteration_identities})
        != len(transliteration_identities)
    ):
        raise ElasticsearchProjectionError(
            "index transliterations are not canonical",
            code="document_invalid",
        )
    transliteration_raw = {item["raw"] for item in transliteration_identities}
    if any(
        item["alias_kind"] == "transliteration"
        and item["raw"] not in transliteration_raw
        for item in normalized_aliases
    ):
        raise ElasticsearchProjectionError(
            "transliteration alias lost its explicit provenance",
            code="document_invalid",
        )
    digests = _closed(
        document.get("digests"),
        {
            "policy_sha256",
            "index_contract_sha256",
            "source_projection_sha256",
            "content_sha256",
        },
        "digests",
    )
    for name, digest_value in digests.items():
        _digest(digest_value, "digests.%s" % name)
    content_sha256 = _digest_json(_content_basis(document))
    basis = {
        key: _copy_json(item)
        for key, item in document.items()
        if key != "projection_sha256"
    }
    if (
        digests.get("policy_sha256") != INDEX_POLICY_SHA256
        or digests.get("index_contract_sha256") != contract["contract_sha256"]
        or digests.get("content_sha256") != content_sha256
        or document.get("projection_sha256") != _digest_json(basis)
    ):
        raise ElasticsearchProjectionError(
            "index document digest binding is invalid",
            code="document_drift",
        )
    return document


def _document_manifest_item(document: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "document_id": document["document_id"],
        "language": document["language"],
        "content_sha256": document["digests"]["content_sha256"],
        "projection_sha256": document["projection_sha256"],
    }


def _validated_document_manifest(value: Any, field: str) -> list[Dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise ElasticsearchProjectionError(
            "%s is not a non-empty document manifest" % field,
            code="manifest_invalid",
        )
    result = []
    for index, item in enumerate(value):
        row = _closed(
            item,
            {"document_id", "language", "content_sha256", "projection_sha256"},
            "%s[%d]" % (field, index),
        )
        language = _text(
            row.get("language"),
            "%s[%d].language" % (field, index),
            maximum=16,
        ).lower()
        normalized = {
            "document_id": _text(
                row.get("document_id"),
                "%s[%d].document_id" % (field, index),
                maximum=512,
            ),
            "language": language,
            "content_sha256": _digest(
                row.get("content_sha256"),
                "%s[%d].content_sha256" % (field, index),
            ),
            "projection_sha256": _digest(
                row.get("projection_sha256"),
                "%s[%d].projection_sha256" % (field, index),
            ),
        }
        if language not in SUPPORTED_LANGUAGES or normalized != row:
            raise ElasticsearchProjectionError(
                "%s contains an incompatible document row" % field,
                code="manifest_invalid",
            )
        result.append(normalized)
    document_ids = [item["document_id"] for item in result]
    if document_ids != sorted(document_ids) or len(set(document_ids)) != len(result):
        raise ElasticsearchProjectionError(
            "%s is not strictly ordered and unique" % field,
            code="manifest_invalid",
        )
    return result


def build_bulk_projection(
    documents: Sequence[Mapping[str, Any]],
    *,
    index_name: str,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> BulkProjection:
    """Encode one bounded, sorted, content-bound Elasticsearch bulk request."""

    contract = _validated_contract(index_contract)
    physical_index = _shadow_index_name(index_name, "index_name")
    if physical_index == SERVING_ALIAS:
        raise ElasticsearchProjectionError(
            "bulk projection must target a physical index, never the serving alias",
            code="serving_activation_forbidden",
        )
    if (
        not isinstance(documents, Sequence)
        or isinstance(documents, (str, bytes, bytearray))
        or not documents
        or len(documents) > MAX_DOCUMENTS_PER_BULK
    ):
        raise ElasticsearchProjectionError(
            "bulk document count is outside its bound",
            code="bulk_unbounded",
        )
    checked = [
        validate_index_document(item, index_contract=contract) for item in documents
    ]
    checked.sort(key=lambda item: item["document_id"])
    if len({item["document_id"] for item in checked}) != len(checked):
        raise ElasticsearchProjectionError(
            "bulk document identities must be unique",
            code="bulk_duplicate",
        )
    snapshots = {
        (item["source_snapshot_id"], item["source_snapshot_sha256"])
        for item in checked
    }
    if len(snapshots) != 1:
        raise ElasticsearchProjectionError(
            "bulk documents must share one source snapshot",
            code="bulk_snapshot_mismatch",
        )
    lines = []
    for item in checked:
        lines.append(
            canonical_json(
                {"create": {"_id": item["document_id"], "_index": physical_index}}
            )
        )
        lines.append(canonical_json(item))
    body = ("\n".join(lines) + "\n").encode("utf-8")
    if len(body) > MAX_BULK_BYTES:
        raise ElasticsearchProjectionError(
            "bulk body exceeds its byte bound",
            code="bulk_unbounded",
        )
    source_snapshot_id, source_snapshot_sha256 = next(iter(snapshots))
    content_manifest = [_document_manifest_item(item) for item in checked]
    basis = {
        "schema_version": BULK_RECEIPT_SCHEMA,
        "operation": "create_only_rebuild_batch",
        "index_name": physical_index,
        "request": {
            "method": "POST",
            "path": "/%s/_bulk?refresh=false" % physical_index,
            "content_type": "application/x-ndjson",
            "body_bytes": len(body),
            "body_sha256": _digest_bytes(body),
        },
        "document_count": len(checked),
        "first_document_id": checked[0]["document_id"],
        "last_document_id": checked[-1]["document_id"],
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_sha256": source_snapshot_sha256,
        "policy_sha256": INDEX_POLICY_SHA256,
        "index_contract_sha256": contract["contract_sha256"],
        "document_manifest": content_manifest,
        "content_manifest_sha256": _digest_json(content_manifest),
        "bounded": True,
        "serving_activation": False,
    }
    return BulkProjection(
        body=body,
        receipt={**basis, "receipt_sha256": _digest_json(basis)},
    )


def _validate_bulk_projection(
    value: BulkProjection,
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> BulkProjection:
    contract = _validated_contract(index_contract)
    if (
        not isinstance(value, BulkProjection)
        or not isinstance(value.body, bytes)
        or not value.body
        or len(value.body) > MAX_BULK_BYTES
    ):
        raise ElasticsearchProjectionError(
            "bulk projection is invalid",
            code="bulk_invalid",
        )
    fields = {
        "schema_version",
        "operation",
        "index_name",
        "request",
        "document_count",
        "first_document_id",
        "last_document_id",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "policy_sha256",
        "index_contract_sha256",
        "document_manifest",
        "content_manifest_sha256",
        "bounded",
        "serving_activation",
        "receipt_sha256",
    }
    receipt = dict(_closed(_copy_json(value.receipt), fields, "bulk receipt"))
    request = _closed(
        receipt.get("request"),
        {"method", "path", "content_type", "body_bytes", "body_sha256"},
        "bulk request",
    )
    basis = {key: item for key, item in receipt.items() if key != "receipt_sha256"}
    index_name = _shadow_index_name(receipt.get("index_name"), "index_name")
    count = receipt.get("document_count")
    manifest = _validated_document_manifest(
        receipt.get("document_manifest"),
        "bulk receipt document_manifest",
    )
    if (
        receipt.get("schema_version") != BULK_RECEIPT_SCHEMA
        or receipt.get("operation") != "create_only_rebuild_batch"
        or receipt.get("policy_sha256") != INDEX_POLICY_SHA256
        or receipt.get("index_contract_sha256") != contract["contract_sha256"]
        or receipt.get("bounded") is not True
        or receipt.get("serving_activation") is not False
        or not isinstance(count, int)
        or isinstance(count, bool)
        or not 1 <= count <= MAX_DOCUMENTS_PER_BULK
        or request.get("method") != "POST"
        or request.get("path") != "/%s/_bulk?refresh=false" % index_name
        or request.get("content_type") != "application/x-ndjson"
        or request.get("body_bytes") != len(value.body)
        or request.get("body_sha256") != _digest_bytes(value.body)
        or receipt.get("receipt_sha256") != _digest_json(basis)
        or index_name == SERVING_ALIAS
        or len(manifest) != count
    ):
        raise ElasticsearchProjectionError(
            "bulk projection receipt does not bind its request",
            code="bulk_invalid",
        )

    # The receipt hash is not authority over the request body. Parse and
    # revalidate every NDJSON line so a recomputed receipt cannot launder a
    # delete/update/index action, a serving-alias target, or an invalid source
    # document into the injected transport.
    if not value.body.endswith(b"\n"):
        raise ElasticsearchProjectionError(
            "bulk body is not canonical newline-delimited JSON",
            code="bulk_invalid",
        )
    raw_lines = value.body.split(b"\n")
    if (
        raw_lines[-1] != b""
        or any(not line for line in raw_lines[:-1])
        or len(raw_lines) != (count * 2) + 1
    ):
        raise ElasticsearchProjectionError(
            "bulk body does not contain exact action-document pairs",
            code="bulk_invalid",
        )
    checked_documents: list[Dict[str, Any]] = []
    for offset in range(0, count * 2, 2):
        action_raw = raw_lines[offset]
        document_raw = raw_lines[offset + 1]
        try:
            action_text = action_raw.decode("utf-8", errors="strict")
            document_text = document_raw.decode("utf-8", errors="strict")
            action = json.loads(
                action_text,
                object_pairs_hook=_reject_duplicate_members,
                parse_constant=_reject_nonfinite,
            )
            document_value = json.loads(
                document_text,
                object_pairs_hook=_reject_duplicate_members,
                parse_constant=_reject_nonfinite,
            )
        except (UnicodeDecodeError, ValueError, TypeError):
            raise ElasticsearchProjectionError(
                "bulk body contains malformed JSON",
                code="bulk_invalid",
            ) from None
        if (
            not isinstance(action, Mapping)
            or set(action) != {"create"}
            or not isinstance(action.get("create"), Mapping)
            or set(action["create"]) != {"_id", "_index"}
            or canonical_json(action).encode("utf-8") != action_raw
            or canonical_json(document_value).encode("utf-8") != document_raw
        ):
            raise ElasticsearchProjectionError(
                "bulk body permits only exact canonical create actions",
                code="bulk_action_forbidden",
            )
        action_id = _text(
            action["create"].get("_id"),
            "bulk action _id",
            maximum=512,
        )
        action_index = _index_name(
            action["create"].get("_index"),
            "bulk action _index",
        )
        if action_index != index_name or action_index == SERVING_ALIAS:
            raise ElasticsearchProjectionError(
                "bulk create action changed its shadow physical index",
                code="bulk_action_forbidden",
            )
        document = validate_index_document(
            document_value,
            index_contract=contract,
        )
        if action_id != document["document_id"]:
            raise ElasticsearchProjectionError(
                "bulk create action and document identity differ",
                code="bulk_invalid",
            )
        checked_documents.append(document)

    document_ids = [document["document_id"] for document in checked_documents]
    snapshots = {
        (document["source_snapshot_id"], document["source_snapshot_sha256"])
        for document in checked_documents
    }
    expected_manifest = [
        _document_manifest_item(document) for document in checked_documents
    ]
    if (
        document_ids != sorted(document_ids)
        or len(set(document_ids)) != count
        or len(snapshots) != 1
        or manifest != expected_manifest
        or receipt.get("content_manifest_sha256")
        != _digest_json(expected_manifest)
        or receipt.get("first_document_id") != document_ids[0]
        or receipt.get("last_document_id") != document_ids[-1]
        or (
            receipt.get("source_snapshot_id"),
            receipt.get("source_snapshot_sha256"),
        )
        != next(iter(snapshots))
    ):
        raise ElasticsearchProjectionError(
            "bulk body does not close its ordered content and source manifest",
            code="bulk_invalid",
        )
    return BulkProjection(body=value.body, receipt=receipt)


def build_eligible_inventory_receipt(
    documents: Sequence[Mapping[str, Any]],
    *,
    scan_started_at_beginning: bool,
    scan_reached_terminal_cursor: bool,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Close the canonical SQLite namespace-zero inventory.

    This is deliberately distinct from a bulk request. The caller must attest
    that the ordered eligible scan started before the first document and
    reached its terminal cursor; a page or arbitrary sample cannot produce a
    full-corpus receipt.
    """

    contract = _validated_contract(index_contract)
    if (
        scan_started_at_beginning is not True
        or scan_reached_terminal_cursor is not True
        or not isinstance(documents, Sequence)
        or isinstance(documents, (str, bytes, bytearray))
        or not documents
        or len(documents) > MAX_ELIGIBLE_DOCUMENTS
    ):
        raise ElasticsearchProjectionError(
            "eligible inventory requires one complete bounded canonical scan",
            code="inventory_incomplete",
        )
    checked = [
        validate_index_document(document, index_contract=contract)
        for document in documents
    ]
    checked.sort(key=lambda document: document["document_id"])
    if len({document["document_id"] for document in checked}) != len(checked):
        raise ElasticsearchProjectionError(
            "eligible inventory contains duplicate document identities",
            code="inventory_invalid",
        )
    snapshots = {
        (document["source_snapshot_id"], document["source_snapshot_sha256"])
        for document in checked
    }
    if len(snapshots) != 1:
        raise ElasticsearchProjectionError(
            "eligible inventory spans source snapshots",
            code="inventory_invalid",
        )
    manifest = [_document_manifest_item(document) for document in checked]
    language_counts = {
        language: sum(
            1 for document in checked if document["language"] == language
        )
        for language in SUPPORTED_LANGUAGES
    }
    if any(count < 1 for count in language_counts.values()):
        raise ElasticsearchProjectionError(
            "full-corpus inventory must explicitly close all six languages",
            code="inventory_languages_incomplete",
        )
    source_snapshot_id, source_snapshot_sha256 = next(iter(snapshots))
    basis = {
        "schema_version": ELIGIBLE_INVENTORY_SCHEMA,
        "canonical_store": "hapa_language_sqlite",
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_sha256": source_snapshot_sha256,
        "policy_sha256": INDEX_POLICY_SHA256,
        "index_contract_sha256": contract["contract_sha256"],
        "eligibility_truth": {
            "numeric_namespace": 0,
            "namespace_status": "verified_main",
            "eligibility": "eligible_namespace_zero",
            "rights_status": "verified_local_sources",
            "redistribution_allowed": True,
        },
        "scan_closure": {
            "order": "document_id_ascending",
            "started_at_beginning": True,
            "started_after_document_id": None,
            "reached_terminal_cursor": True,
            "next_after_document_id": None,
        },
        "eligible_document_count": len(checked),
        "eligible_language_counts": language_counts,
        "first_document_id": manifest[0]["document_id"],
        "last_document_id": manifest[-1]["document_id"],
        "document_manifest_sha256": _digest_json(manifest),
        "all_supported_languages_explicit": True,
        "complete_eligible_inventory": True,
    }
    return {**basis, "receipt_sha256": _digest_json(basis)}


def _validated_eligible_inventory_receipt(
    value: Mapping[str, Any],
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    contract = _validated_contract(index_contract)
    fields = {
        "schema_version",
        "canonical_store",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "policy_sha256",
        "index_contract_sha256",
        "eligibility_truth",
        "scan_closure",
        "eligible_document_count",
        "eligible_language_counts",
        "first_document_id",
        "last_document_id",
        "document_manifest_sha256",
        "all_supported_languages_explicit",
        "complete_eligible_inventory",
        "receipt_sha256",
    }
    receipt = dict(
        _closed(_copy_json(value), fields, "eligible inventory receipt")
    )
    truth = _closed(
        receipt.get("eligibility_truth"),
        {
            "numeric_namespace",
            "namespace_status",
            "eligibility",
            "rights_status",
            "redistribution_allowed",
        },
        "eligible inventory truth",
    )
    scan = _closed(
        receipt.get("scan_closure"),
        {
            "order",
            "started_at_beginning",
            "started_after_document_id",
            "reached_terminal_cursor",
            "next_after_document_id",
        },
        "eligible inventory scan closure",
    )
    language_counts = receipt.get("eligible_language_counts")
    count = receipt.get("eligible_document_count")
    basis = {key: item for key, item in receipt.items() if key != "receipt_sha256"}
    if (
        receipt.get("schema_version") != ELIGIBLE_INVENTORY_SCHEMA
        or receipt.get("canonical_store") != "hapa_language_sqlite"
        or receipt.get("policy_sha256") != INDEX_POLICY_SHA256
        or receipt.get("index_contract_sha256") != contract["contract_sha256"]
        or not isinstance(language_counts, Mapping)
        or set(language_counts) != set(SUPPORTED_LANGUAGES)
        or any(
            not isinstance(language_counts[language], int)
            or isinstance(language_counts[language], bool)
            or language_counts[language] < 1
            for language in SUPPORTED_LANGUAGES
        )
        or not isinstance(count, int)
        or isinstance(count, bool)
        or not 1 <= count <= MAX_ELIGIBLE_DOCUMENTS
        or sum(language_counts.values()) != count
        or truth
        != {
            "numeric_namespace": 0,
            "namespace_status": "verified_main",
            "eligibility": "eligible_namespace_zero",
            "rights_status": "verified_local_sources",
            "redistribution_allowed": True,
        }
        or scan
        != {
            "order": "document_id_ascending",
            "started_at_beginning": True,
            "started_after_document_id": None,
            "reached_terminal_cursor": True,
            "next_after_document_id": None,
        }
        or receipt.get("all_supported_languages_explicit") is not True
        or receipt.get("complete_eligible_inventory") is not True
        or receipt.get("receipt_sha256") != _digest_json(basis)
    ):
        raise ElasticsearchProjectionError(
            "eligible inventory receipt is incomplete or drifted",
            code="inventory_invalid",
        )
    _text(
        receipt.get("source_snapshot_id"),
        "eligible inventory source_snapshot_id",
        maximum=512,
    )
    _digest(
        receipt.get("source_snapshot_sha256"),
        "eligible inventory source_snapshot_sha256",
    )
    _digest(
        receipt.get("document_manifest_sha256"),
        "eligible inventory document_manifest_sha256",
    )
    first = _text(
        receipt.get("first_document_id"),
        "eligible inventory first_document_id",
        maximum=512,
    )
    last = _text(
        receipt.get("last_document_id"),
        "eligible inventory last_document_id",
        maximum=512,
    )
    if first > last:
        raise ElasticsearchProjectionError(
            "eligible inventory range is invalid",
            code="inventory_invalid",
        )
    return receipt


def build_full_corpus_projection(
    bulk_projections: Sequence[BulkProjection],
    *,
    eligible_inventory_receipt: Mapping[str, Any],
    index_contract: Optional[Mapping[str, Any]] = None,
) -> FullCorpusProjection:
    """Close multiple <=500-document bodies against one terminal inventory."""

    contract = _validated_contract(index_contract)
    inventory = _validated_eligible_inventory_receipt(
        eligible_inventory_receipt,
        index_contract=contract,
    )
    if (
        not isinstance(bulk_projections, Sequence)
        or isinstance(bulk_projections, (str, bytes, bytearray))
        or not bulk_projections
        or len(bulk_projections) > MAX_BATCHES_PER_FULL_CORPUS
    ):
        raise ElasticsearchProjectionError(
            "full-corpus projection batch count is outside its bound",
            code="full_corpus_invalid",
        )
    batches = tuple(
        _validate_bulk_projection(batch, index_contract=contract)
        for batch in bulk_projections
    )
    indexes = {batch.receipt["index_name"] for batch in batches}
    snapshots = {
        (
            batch.receipt["source_snapshot_id"],
            batch.receipt["source_snapshot_sha256"],
        )
        for batch in batches
    }
    if len(indexes) != 1 or len(snapshots) != 1:
        raise ElasticsearchProjectionError(
            "full-corpus batches changed index or snapshot",
            code="full_corpus_invalid",
        )
    manifest = [
        item
        for batch in batches
        for item in batch.receipt["document_manifest"]
    ]
    checked_manifest = _validated_document_manifest(
        manifest,
        "full-corpus document_manifest",
    )
    language_counts = {
        language: sum(
            1 for item in checked_manifest if item["language"] == language
        )
        for language in SUPPORTED_LANGUAGES
    }
    source_snapshot_id, source_snapshot_sha256 = next(iter(snapshots))
    if (
        source_snapshot_id != inventory["source_snapshot_id"]
        or source_snapshot_sha256 != inventory["source_snapshot_sha256"]
        or len(checked_manifest) != inventory["eligible_document_count"]
        or language_counts != inventory["eligible_language_counts"]
        or checked_manifest[0]["document_id"] != inventory["first_document_id"]
        or checked_manifest[-1]["document_id"] != inventory["last_document_id"]
        or _digest_json(checked_manifest)
        != inventory["document_manifest_sha256"]
    ):
        raise ElasticsearchProjectionError(
            "full-corpus batches do not exactly cover the terminal inventory",
            code="full_corpus_incomplete",
        )
    batch_closures = [
        {
            "batch_ordinal": ordinal,
            "receipt_sha256": batch.receipt["receipt_sha256"],
            "body_sha256": batch.receipt["request"]["body_sha256"],
            "document_count": batch.receipt["document_count"],
            "first_document_id": batch.receipt["first_document_id"],
            "last_document_id": batch.receipt["last_document_id"],
        }
        for ordinal, batch in enumerate(batches)
    ]
    basis = {
        "schema_version": FULL_CORPUS_CLOSURE_SCHEMA,
        "eligible_inventory_receipt": inventory,
        "physical_index_name": next(iter(indexes)),
        "source_snapshot_id": source_snapshot_id,
        "source_snapshot_sha256": source_snapshot_sha256,
        "policy_sha256": INDEX_POLICY_SHA256,
        "index_contract_sha256": contract["contract_sha256"],
        "batch_document_limit": MAX_DOCUMENTS_PER_BULK,
        "batch_count": len(batches),
        "batch_closures": batch_closures,
        "total_eligible_document_count": len(checked_manifest),
        "eligible_language_counts": language_counts,
        "document_manifest_sha256": _digest_json(checked_manifest),
        "all_batches_strictly_validated": True,
        "all_eligible_documents_closed": True,
        "all_supported_languages_closed": True,
        "serving_activation": False,
    }
    return FullCorpusProjection(
        batches=batches,
        closure={**basis, "closure_sha256": _digest_json(basis)},
    )


def _validated_full_corpus_projection(
    value: FullCorpusProjection,
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> FullCorpusProjection:
    if (
        not isinstance(value, FullCorpusProjection)
        or not isinstance(value.batches, tuple)
        or not isinstance(value.closure, Mapping)
    ):
        raise ElasticsearchProjectionError(
            "full-corpus projection is invalid",
            code="full_corpus_invalid",
        )
    inventory = value.closure.get("eligible_inventory_receipt")
    rebuilt = build_full_corpus_projection(
        value.batches,
        eligible_inventory_receipt=inventory,
        index_contract=index_contract,
    )
    if canonical_json(rebuilt.closure) != canonical_json(value.closure):
        raise ElasticsearchProjectionError(
            "full-corpus batch closure drifted",
            code="full_corpus_invalid",
        )
    return rebuilt


def validate_full_corpus_projection(
    value: FullCorpusProjection,
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> FullCorpusProjection:
    """Validate one complete shadow projection without executing transport.

    This public wrapper keeps live runtimes on the same closed validation spine
    as fixture builders.  It does not create an index, write an alias, or make a
    network request.
    """

    return _validated_full_corpus_projection(
        value,
        index_contract=index_contract,
    )


def build_rebuild_plan(
    documents: Sequence[Mapping[str, Any]],
    *,
    eligible_inventory_receipt: Optional[Mapping[str, Any]] = None,
    current_index_name: Optional[str] = None,
    serving_alias: str = SERVING_ALIAS,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Plan a deterministic rebuild and reviewed atomic alias cutover."""

    contract = _validated_contract(index_contract)
    alias = _index_name(serving_alias, "serving_alias")
    if alias != SERVING_ALIAS:
        raise ElasticsearchProjectionError(
            "rebuild plan must use the canonical serving alias",
            code="index_invalid",
        )
    if current_index_name is not None:
        current_index = _index_name(current_index_name, "current_index_name")
        if current_index == alias:
            raise ElasticsearchProjectionError(
                "current alias target must be a physical index",
                code="index_invalid",
            )
    else:
        current_index = None
    temporary_index = "hapa-language-search-v1-shadow-pending"
    first_bulk = build_bulk_projection(
        documents,
        index_name=temporary_index,
        index_contract=contract,
    )
    bounded_content_sha256 = first_bulk.receipt["content_manifest_sha256"]
    snapshot_sha256 = first_bulk.receipt["source_snapshot_sha256"]
    if eligible_inventory_receipt is None:
        inventory_receipt_sha256 = None
        content_sha256 = bounded_content_sha256
        expected_document_count = first_bulk.receipt["document_count"]
        projection_scope = "bounded_batch_only"
        status = "bounded_batch_planned_not_full_corpus"
    else:
        inventory = _validated_eligible_inventory_receipt(
            eligible_inventory_receipt,
            index_contract=contract,
        )
        if (
            inventory["source_snapshot_id"]
            != first_bulk.receipt["source_snapshot_id"]
            or inventory["source_snapshot_sha256"] != snapshot_sha256
        ):
            raise ElasticsearchProjectionError(
                "rebuild batch and eligible inventory use different snapshots",
                code="inventory_invalid",
            )
        inventory_receipt_sha256 = inventory["receipt_sha256"]
        content_sha256 = inventory["document_manifest_sha256"]
        expected_document_count = inventory["eligible_document_count"]
        projection_scope = "bounded_batch_bound_to_terminal_inventory"
        status = "bounded_batch_planned_against_full_inventory"
    physical_index = "hapa-language-search-v1-shadow-%s-%s" % (
        snapshot_sha256[:12],
        content_sha256[:12],
    )
    bulk = build_bulk_projection(
        documents,
        index_name=physical_index,
        index_contract=contract,
    )
    create_body = {
        "settings": _copy_json(contract["settings"]),
        "mappings": _copy_json(contract["mappings"]),
        "aliases": {},
    }
    create_raw = canonical_json(create_body).encode("utf-8")
    actions = []
    if current_index is not None:
        actions.append({"remove": {"alias": alias, "index": current_index}})
    actions.append(
        {
            "add": {
                "alias": alias,
                "index": physical_index,
                "is_write_index": False,
            }
        }
    )
    cutover_body = {"actions": actions}
    cutover_raw = canonical_json(cutover_body).encode("utf-8")
    basis = {
        "schema_version": REBUILD_PLAN_SCHEMA,
        "policy_sha256": INDEX_POLICY_SHA256,
        "index_contract_sha256": contract["contract_sha256"],
        "source_snapshot_id": bulk.receipt["source_snapshot_id"],
        "source_snapshot_sha256": snapshot_sha256,
        "content_manifest_sha256": content_sha256,
        "expected_document_count": expected_document_count,
        "bounded_batch_content_manifest_sha256": bulk.receipt[
            "content_manifest_sha256"
        ],
        "bounded_batch_document_count": bulk.receipt["document_count"],
        "eligible_inventory_receipt_sha256": inventory_receipt_sha256,
        "projection_scope": projection_scope,
        "full_corpus_readiness_requires_closure": True,
        "physical_index_name": physical_index,
        "serving_alias": alias,
        "expected_current_index_name": current_index,
        "create_request": {
            "method": "PUT",
            "path": "/%s" % physical_index,
            "content_type": "application/json",
            "body": create_body,
            "body_sha256": _digest_bytes(create_raw),
        },
        "bulk_receipt": _copy_json(bulk.receipt),
        "verification_gate": {
            "require_engine_major": list(SUPPORTED_ENGINE_MAJORS),
            "require_exact_policy_digest": True,
            "require_exact_contract_digest": True,
            "require_exact_snapshot_digest": True,
            "require_exact_content_manifest_digest": True,
            "require_exact_document_count": True,
            "require_zero_failed_documents": True,
            "require_terminal_full_corpus_inventory": True,
            "require_all_six_language_counts": True,
        },
        "atomic_alias_cutover": {
            "method": "POST",
            "path": "/_aliases",
            "content_type": "application/json",
            "body": cutover_body,
            "body_sha256": _digest_bytes(cutover_raw),
            "single_atomic_request": True,
            "operator_review_required": True,
            "projection_transport_permitted": False,
        },
        "status": status,
        "serving_active": False,
        "sqlite_remains_canonical": True,
    }
    return {**basis, "plan_sha256": _digest_json(basis)}


def _validated_rebuild_plan(
    value: Mapping[str, Any],
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    contract = _validated_contract(index_contract)
    fields = {
        "schema_version",
        "policy_sha256",
        "index_contract_sha256",
        "source_snapshot_id",
        "source_snapshot_sha256",
        "content_manifest_sha256",
        "expected_document_count",
        "bounded_batch_content_manifest_sha256",
        "bounded_batch_document_count",
        "eligible_inventory_receipt_sha256",
        "projection_scope",
        "full_corpus_readiness_requires_closure",
        "physical_index_name",
        "serving_alias",
        "expected_current_index_name",
        "create_request",
        "bulk_receipt",
        "verification_gate",
        "atomic_alias_cutover",
        "status",
        "serving_active",
        "sqlite_remains_canonical",
        "plan_sha256",
    }
    plan = dict(_closed(_copy_json(value), fields, "rebuild plan"))
    basis = {key: item for key, item in plan.items() if key != "plan_sha256"}
    physical_index = _shadow_index_name(
        plan.get("physical_index_name"),
        "physical_index_name",
    )
    alias = _index_name(plan.get("serving_alias"), "serving_alias")
    if alias != SERVING_ALIAS:
        raise ElasticsearchProjectionError(
            "rebuild plan serving alias is incompatible",
            code="plan_invalid",
        )
    current_index = plan.get("expected_current_index_name")
    if current_index is not None:
        current_index = _index_name(
            current_index,
            "expected_current_index_name",
        )
    snapshot_sha256 = _digest(
        plan.get("source_snapshot_sha256"),
        "source_snapshot_sha256",
    )
    content_sha256 = _digest(
        plan.get("content_manifest_sha256"),
        "content_manifest_sha256",
    )
    expected_physical_index = "hapa-language-search-v1-shadow-%s-%s" % (
        snapshot_sha256[:12],
        content_sha256[:12],
    )
    expected_count = plan.get("expected_document_count")
    bounded_count = plan.get("bounded_batch_document_count")
    bounded_content_sha256 = _digest(
        plan.get("bounded_batch_content_manifest_sha256"),
        "bounded_batch_content_manifest_sha256",
    )
    inventory_receipt_sha256 = plan.get("eligible_inventory_receipt_sha256")
    if inventory_receipt_sha256 is None:
        expected_projection_scope = "bounded_batch_only"
        expected_status = "bounded_batch_planned_not_full_corpus"
    else:
        _digest(
            inventory_receipt_sha256,
            "eligible_inventory_receipt_sha256",
        )
        expected_projection_scope = "bounded_batch_bound_to_terminal_inventory"
        expected_status = "bounded_batch_planned_against_full_inventory"
    create = _closed(
        plan.get("create_request"),
        {"method", "path", "content_type", "body", "body_sha256"},
        "create_request",
    )
    create_body = _closed(
        create.get("body"),
        {"settings", "mappings", "aliases"},
        "create_request.body",
    )
    create_raw = canonical_json(create_body).encode("utf-8")
    bulk = dict(
        _closed(
            plan.get("bulk_receipt"),
            {
                "schema_version",
                "operation",
                "index_name",
                "request",
                "document_count",
                "first_document_id",
                "last_document_id",
                "source_snapshot_id",
                "source_snapshot_sha256",
                "policy_sha256",
                "index_contract_sha256",
                "document_manifest",
                "content_manifest_sha256",
                "bounded",
                "serving_activation",
                "receipt_sha256",
            },
            "bulk_receipt",
        )
    )
    bulk_request = _closed(
        bulk.get("request"),
        {"method", "path", "content_type", "body_bytes", "body_sha256"},
        "bulk_receipt.request",
    )
    bulk_basis = {
        key: item for key, item in bulk.items() if key != "receipt_sha256"
    }
    bulk_manifest = _validated_document_manifest(
        bulk.get("document_manifest"),
        "rebuild plan bulk document_manifest",
    )
    verification = _closed(
        plan.get("verification_gate"),
        {
            "require_engine_major",
            "require_exact_policy_digest",
            "require_exact_contract_digest",
            "require_exact_snapshot_digest",
            "require_exact_content_manifest_digest",
            "require_exact_document_count",
            "require_zero_failed_documents",
            "require_terminal_full_corpus_inventory",
            "require_all_six_language_counts",
        },
        "verification_gate",
    )
    expected_verification = {
        "require_engine_major": list(SUPPORTED_ENGINE_MAJORS),
        "require_exact_policy_digest": True,
        "require_exact_contract_digest": True,
        "require_exact_snapshot_digest": True,
        "require_exact_content_manifest_digest": True,
        "require_exact_document_count": True,
        "require_zero_failed_documents": True,
        "require_terminal_full_corpus_inventory": True,
        "require_all_six_language_counts": True,
    }
    cutover = _closed(
        plan.get("atomic_alias_cutover"),
        {
            "method",
            "path",
            "content_type",
            "body",
            "body_sha256",
            "single_atomic_request",
            "operator_review_required",
            "projection_transport_permitted",
        },
        "atomic_alias_cutover",
    )
    cutover_body = _closed(
        cutover.get("body"),
        {"actions"},
        "atomic_alias_cutover.body",
    )
    actions = []
    if current_index is not None:
        actions.append({"remove": {"alias": alias, "index": current_index}})
    actions.append(
        {
            "add": {
                "alias": alias,
                "index": physical_index,
                "is_write_index": False,
            }
        }
    )
    cutover_raw = canonical_json(cutover_body).encode("utf-8")
    if (
        plan.get("schema_version") != REBUILD_PLAN_SCHEMA
        or plan.get("policy_sha256") != INDEX_POLICY_SHA256
        or plan.get("index_contract_sha256") != contract["contract_sha256"]
        or physical_index != expected_physical_index
        or physical_index == alias
        or current_index in {physical_index, alias}
        or not isinstance(expected_count, int)
        or isinstance(expected_count, bool)
        or not 1 <= expected_count <= MAX_ELIGIBLE_DOCUMENTS
        or not isinstance(bounded_count, int)
        or isinstance(bounded_count, bool)
        or not 1 <= bounded_count <= MAX_DOCUMENTS_PER_BULK
        or expected_count < bounded_count
        or plan.get("projection_scope") != expected_projection_scope
        or plan.get("full_corpus_readiness_requires_closure") is not True
        or create.get("method") != "PUT"
        or create.get("path") != "/%s" % physical_index
        or create.get("content_type") != "application/json"
        or create_body.get("settings") != contract["settings"]
        or create_body.get("mappings") != contract["mappings"]
        or create_body.get("aliases") != {}
        or create.get("body_sha256") != _digest_bytes(create_raw)
        or bulk.get("schema_version") != BULK_RECEIPT_SCHEMA
        or bulk.get("operation") != "create_only_rebuild_batch"
        or bulk.get("index_name") != physical_index
        or bulk.get("document_count") != bounded_count
        or bulk.get("source_snapshot_id") != plan.get("source_snapshot_id")
        or bulk.get("source_snapshot_sha256") != snapshot_sha256
        or bulk.get("policy_sha256") != INDEX_POLICY_SHA256
        or bulk.get("index_contract_sha256") != contract["contract_sha256"]
        or len(bulk_manifest) != bounded_count
        or bulk.get("first_document_id") != bulk_manifest[0]["document_id"]
        or bulk.get("last_document_id") != bulk_manifest[-1]["document_id"]
        or bulk.get("content_manifest_sha256") != bounded_content_sha256
        or bounded_content_sha256 != _digest_json(bulk_manifest)
        or (
            inventory_receipt_sha256 is None
            and (
                expected_count != bounded_count
                or content_sha256 != bounded_content_sha256
            )
        )
        or bulk.get("bounded") is not True
        or bulk.get("serving_activation") is not False
        or bulk_request.get("method") != "POST"
        or bulk_request.get("path")
        != "/%s/_bulk?refresh=false" % physical_index
        or bulk_request.get("content_type") != "application/x-ndjson"
        or not isinstance(bulk_request.get("body_bytes"), int)
        or isinstance(bulk_request.get("body_bytes"), bool)
        or not 0 < bulk_request.get("body_bytes") <= MAX_BULK_BYTES
        or _DIGEST.fullmatch(str(bulk_request.get("body_sha256"))) is None
        or bulk.get("receipt_sha256") != _digest_json(bulk_basis)
        or verification != expected_verification
        or cutover.get("method") != "POST"
        or plan.get("status") != expected_status
        or plan.get("serving_active") is not False
        or plan.get("sqlite_remains_canonical") is not True
        or cutover.get("path") != "/_aliases"
        or cutover.get("content_type") != "application/json"
        or cutover_body.get("actions") != actions
        or cutover.get("body_sha256") != _digest_bytes(cutover_raw)
        or cutover.get("single_atomic_request") is not True
        or cutover.get("operator_review_required") is not True
        or cutover.get("projection_transport_permitted") is not False
        or plan.get("plan_sha256") != _digest_json(basis)
    ):
        raise ElasticsearchProjectionError(
            "rebuild plan is incompatible or drifted",
            code="plan_invalid",
        )
    return plan


def validate_rebuild_plan(
    value: Mapping[str, Any],
    *,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate one deterministic shadow plan without executing it."""

    return _validated_rebuild_plan(value, index_contract=index_contract)


def assess_projection_state(
    rebuild_plan: Mapping[str, Any],
    observation: Mapping[str, Any],
    *,
    full_corpus_projection: Optional[FullCorpusProjection] = None,
    index_contract: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Classify an observation without changing routing or corpus authority."""

    contract = _validated_contract(index_contract)
    plan = _validated_rebuild_plan(rebuild_plan, index_contract=contract)
    full_corpus = None
    if full_corpus_projection is not None:
        full_corpus = _validated_full_corpus_projection(
            full_corpus_projection,
            index_contract=contract,
        )
        batch_receipts = {
            batch.receipt["receipt_sha256"] for batch in full_corpus.batches
        }
        if (
            full_corpus.closure["physical_index_name"]
            != plan["physical_index_name"]
            or full_corpus.closure["source_snapshot_id"]
            != plan["source_snapshot_id"]
            or full_corpus.closure["source_snapshot_sha256"]
            != plan["source_snapshot_sha256"]
            or plan["eligible_inventory_receipt_sha256"] is None
            or full_corpus.closure["eligible_inventory_receipt"][
                "receipt_sha256"
            ]
            != plan["eligible_inventory_receipt_sha256"]
            or full_corpus.closure["document_manifest_sha256"]
            != plan["content_manifest_sha256"]
            or full_corpus.closure["total_eligible_document_count"]
            != plan["expected_document_count"]
            or plan["bulk_receipt"]["receipt_sha256"] not in batch_receipts
        ):
            raise ElasticsearchProjectionError(
                "full-corpus closure does not include the bounded rebuild batch",
                code="full_corpus_plan_mismatch",
            )
        expected_content_sha256 = full_corpus.closure[
            "document_manifest_sha256"
        ]
        expected_document_count = full_corpus.closure[
            "total_eligible_document_count"
        ]
        full_corpus_closure_sha256 = full_corpus.closure["closure_sha256"]
    else:
        expected_content_sha256 = plan["content_manifest_sha256"]
        expected_document_count = plan["expected_document_count"]
        full_corpus_closure_sha256 = None
    fields = {
        "available",
        "engine_major",
        "policy_sha256",
        "index_contract_sha256",
        "source_snapshot_sha256",
        "content_manifest_sha256",
        "indexed_document_count",
        "failed_document_count",
        "alias_target",
    }
    observed = dict(
        _closed(_copy_json(observation), fields, "projection observation")
    )
    if observed.get("available") is not True:
        state = "unavailable"
        reason = "engine_unreachable_or_unobserved"
    elif (
        isinstance(observed.get("engine_major"), bool)
        or observed.get("engine_major") not in SUPPORTED_ENGINE_MAJORS
        or observed.get("policy_sha256") != plan["policy_sha256"]
        or observed.get("index_contract_sha256")
        != plan["index_contract_sha256"]
        or observed.get("alias_target")
        != plan["expected_current_index_name"]
    ):
        state = "incompatible"
        reason = "engine_contract_or_activation_incompatible"
    elif (
        observed.get("source_snapshot_sha256")
        != plan["source_snapshot_sha256"]
        or observed.get("content_manifest_sha256")
        != expected_content_sha256
    ):
        state = "stale"
        reason = "source_or_content_digest_stale"
    elif (
        isinstance(observed.get("indexed_document_count"), bool)
        or not isinstance(observed.get("indexed_document_count"), int)
        or isinstance(observed.get("failed_document_count"), bool)
        or not isinstance(observed.get("failed_document_count"), int)
        or observed.get("indexed_document_count")
        != expected_document_count
        or observed.get("failed_document_count") != 0
    ):
        state = "partial"
        reason = "document_set_incomplete_or_failed"
    elif full_corpus is None:
        state = "partial"
        reason = "terminal_full_corpus_inventory_and_batch_closure_missing"
    else:
        state = "ready_unactivated"
        reason = "exact_full_corpus_shadow_ready_for_operator_review"
    basis = {
        "schema_version": STATE_RECEIPT_SCHEMA,
        "state": state,
        "reason": reason,
        "rebuild_plan_sha256": plan["plan_sha256"],
        "full_corpus_closure_sha256": full_corpus_closure_sha256,
        "corpus_completeness": (
            "terminal_inventory_and_all_batches_closed"
            if full_corpus is not None
            else "unproven_bounded_batch_only"
        ),
        "observation": observed,
        "planned_index_serving": (
            observed.get("alias_target") == plan["physical_index_name"]
        ),
        "serving_activation_performed": False,
        "sqlite_remains_canonical": True,
    }
    return {**basis, "receipt_sha256": _digest_json(basis)}


def _normalize_loopback_origin(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ElasticsearchProjectionError(
            "projection endpoint must be an explicit loopback HTTP origin",
            code="endpoint_invalid",
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise ElasticsearchProjectionError(
            "projection endpoint must be an explicit loopback HTTP origin",
            code="endpoint_invalid",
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
        raise ElasticsearchProjectionError(
            "projection endpoint must be an explicit loopback HTTP origin",
            code="endpoint_invalid",
        )
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return "http://%s:%d" % (host, port)


def _timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ElasticsearchProjectionError(
            "projection timeout is invalid",
            code="timeout_invalid",
        )
    result = float(value)
    if not math.isfinite(result) or not 0 < result <= 60:
        raise ElasticsearchProjectionError(
            "projection timeout is invalid",
            code="timeout_invalid",
        )
    return result


def _reject_duplicate_members(pairs: Sequence[Any]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, member in pairs:
        if key in value:
            raise ValueError("duplicate JSON member")
        value[key] = member
    return value


def _reject_nonfinite(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _decode_transport_response(response: Any) -> Mapping[str, Any]:
    if (
        not isinstance(response, ProjectionTransportResponse)
        or not isinstance(response.status_code, int)
        or isinstance(response.status_code, bool)
        or not 100 <= response.status_code <= 599
        or not isinstance(response.body, bytes)
    ):
        raise ElasticsearchProjectionError(
            "projection transport returned an invalid response",
            code="transport_response_invalid",
            state="unavailable",
            request_sent=True,
            outcome_ambiguous=True,
        )
    if response.status_code == 503:
        raise ElasticsearchProjectionError(
            "projection engine was unavailable after submission",
            code="engine_unavailable",
            state="unavailable",
            request_sent=True,
            outcome_ambiguous=True,
            http_status=503,
        )
    if response.status_code not in {200, 201}:
        state = (
            "incompatible"
            if 400 <= response.status_code < 500
            else "unavailable"
        )
        raise ElasticsearchProjectionError(
            "projection engine rejected the one-shot request",
            code="request_rejected",
            state=state,
            request_sent=True,
            outcome_ambiguous=response.status_code >= 500,
            http_status=response.status_code,
        )
    if (
        not isinstance(response.content_type, str)
        or response.content_type.split(";", 1)[0].strip().lower()
        != "application/json"
        or not response.body
        or len(response.body) > MAX_RESPONSE_BYTES
    ):
        raise ElasticsearchProjectionError(
            "projection engine returned an invalid success response",
            code="success_response_invalid",
            state="incompatible",
            request_sent=True,
            outcome_ambiguous=True,
            http_status=response.status_code,
        )
    try:
        decoded = response.body.decode("utf-8", errors="strict")
        value = json.loads(
            decoded,
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, ValueError, TypeError):
        raise ElasticsearchProjectionError(
            "projection engine returned malformed success JSON",
            code="success_response_invalid",
            state="incompatible",
            request_sent=True,
            outcome_ambiguous=True,
            http_status=response.status_code,
        ) from None
    if not isinstance(value, Mapping):
        raise ElasticsearchProjectionError(
            "projection engine returned an invalid success object",
            code="success_response_invalid",
            state="incompatible",
            request_sent=True,
            outcome_ambiguous=True,
            http_status=response.status_code,
        )
    return value


class OneShotElasticsearchProjectionClient:
    """Execute exactly one injected loopback create or bulk request.

    There is no default transport, credential argument, alias request method,
    redirect behavior, or retry loop. Alias activation is therefore outside
    this client's reachable effects.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        transport: ProjectionTransport,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._endpoint = _normalize_loopback_origin(endpoint)
        if not callable(transport):
            raise ElasticsearchProjectionError(
                "projection transport must be injected",
                code="transport_invalid",
            )
        try:
            signature = inspect.signature(transport)
        except (TypeError, ValueError):
            raise ElasticsearchProjectionError(
                "projection transport must expose its exact callable boundary",
                code="transport_invalid",
            ) from None
        if len(signature.parameters) != 5:
            raise ElasticsearchProjectionError(
                "projection transport must accept the exact five-argument boundary",
                code="transport_invalid",
            )
        self._transport = transport
        self._timeout = _timeout(timeout_seconds)
        self._consumed = False

    def _send_once(
        self,
        *,
        operation: str,
        rebuild_plan: Optional[Mapping[str, Any]] = None,
        bulk_projection: Optional[BulkProjection] = None,
        index_contract: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        # Derive the wire request only from a freshly validated capability.
        # Even direct invocation of this private method cannot supply an
        # arbitrary method, path, alias target, or body.
        if operation == "create" and rebuild_plan is not None and bulk_projection is None:
            plan = _validated_rebuild_plan(
                rebuild_plan,
                index_contract=index_contract,
            )
            request = plan["create_request"]
            method = request["method"]
            path = request["path"]
            content_type = request["content_type"]
            body = canonical_json(request["body"]).encode("utf-8")
            expected_count = None
            if _digest_bytes(body) != request["body_sha256"]:
                raise ElasticsearchProjectionError(
                    "create request body drifted",
                    code="plan_invalid",
                )
        elif operation == "bulk" and bulk_projection is not None and rebuild_plan is None:
            bulk = _validate_bulk_projection(
                bulk_projection,
                index_contract=index_contract,
            )
            request = bulk.receipt["request"]
            method = request["method"]
            path = request["path"]
            content_type = request["content_type"]
            body = bulk.body
            expected_count = bulk.receipt["document_count"]
        else:
            raise ElasticsearchProjectionError(
                "projection operation requires one exact validated capability",
                code="operation_invalid",
            )
        if self._consumed:
            raise ElasticsearchProjectionError(
                "one-shot projection client is already consumed",
                code="one_shot_consumed",
                state="unavailable",
            )
        if path == "/_aliases" or "_alias" in path:
            raise ElasticsearchProjectionError(
                "projection transport cannot activate serving",
                code="serving_activation_forbidden",
            )
        self._consumed = True
        headers = {
            "Content-Type": content_type,
            "X-Hapa-Projection-Mode": "shadow-unactivated",
        }
        try:
            response = self._transport(
                method,
                self._endpoint + path,
                headers,
                body,
                self._timeout,
            )
        except Exception:
            raise ElasticsearchProjectionError(
                "projection transport outcome is unavailable and ambiguous",
                code="transport_unavailable",
                state="unavailable",
                request_sent=True,
                outcome_ambiguous=True,
            ) from None
        decoded = _decode_transport_response(response)
        if operation == "create":
            if decoded.get("acknowledged") is not True:
                raise ElasticsearchProjectionError(
                    "projection create acknowledgement is incompatible",
                    code="create_response_invalid",
                    state="incompatible",
                    request_sent=True,
                    outcome_ambiguous=True,
                    http_status=response.status_code,
                )
        elif operation == "bulk":
            items = decoded.get("items")
            if not isinstance(items, list) or len(items) != expected_count:
                raise ElasticsearchProjectionError(
                    "projection bulk response is incomplete",
                    code="bulk_response_partial",
                    state="partial",
                    request_sent=True,
                    outcome_ambiguous=True,
                    http_status=response.status_code,
                )
            if decoded.get("errors") is not False:
                raise ElasticsearchProjectionError(
                    "projection bulk response contains failures",
                    code="bulk_response_partial",
                    state="partial",
                    request_sent=True,
                    outcome_ambiguous=True,
                    http_status=response.status_code,
                )
            for item in items:
                result = item.get("create") if isinstance(item, Mapping) else None
                status = result.get("status") if isinstance(result, Mapping) else None
                if (
                    not isinstance(result, Mapping)
                    or set(item) != {"create"}
                    or not isinstance(status, int)
                    or isinstance(status, bool)
                    or not 200 <= status < 300
                    or "error" in result
                ):
                    raise ElasticsearchProjectionError(
                        "projection bulk item acknowledgement is incompatible",
                        code="bulk_response_partial",
                        state="partial",
                        request_sent=True,
                        outcome_ambiguous=True,
                        http_status=response.status_code,
                    )
        else:
            raise ElasticsearchProjectionError(
                "projection operation is invalid",
                code="operation_invalid",
            )
        basis = {
            "schema_version": TRANSPORT_RECEIPT_SCHEMA,
            "operation": operation,
            "status": "accepted_unactivated",
            "projection_state": "partial_pending_exact_verification",
            "http_status": response.status_code,
            "request_sha256": _digest_bytes(body),
            "response_sha256": _digest_bytes(response.body),
            "serving_activation": False,
            "automatic_retry_performed": False,
            "credentials_used": False,
        }
        return {**basis, "receipt_sha256": _digest_json(basis)}

    def create_once(
        self,
        rebuild_plan: Mapping[str, Any],
        *,
        index_contract: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        return self._send_once(
            operation="create",
            rebuild_plan=rebuild_plan,
            index_contract=index_contract,
        )

    def bulk_once(
        self,
        bulk_projection: BulkProjection,
        *,
        index_contract: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        return self._send_once(
            operation="bulk",
            bulk_projection=bulk_projection,
            index_contract=index_contract,
        )


__all__ = [
    "BULK_RECEIPT_SCHEMA",
    "ELIGIBLE_INVENTORY_SCHEMA",
    "FULL_CORPUS_CLOSURE_SCHEMA",
    "INDEX_CONTRACT_SCHEMA",
    "INDEX_DOCUMENT_SCHEMA",
    "INDEX_POLICY_SCHEMA",
    "INDEX_POLICY_SHA256",
    "MAX_BULK_BYTES",
    "MAX_BATCHES_PER_FULL_CORPUS",
    "MAX_DOCUMENTS_PER_BULK",
    "MAX_ELIGIBLE_DOCUMENTS",
    "MAX_RESPONSE_BYTES",
    "MAX_TRANSLITERATIONS_PER_DOCUMENT",
    "REBUILD_PLAN_SCHEMA",
    "SERVING_ALIAS",
    "STATE_RECEIPT_SCHEMA",
    "SUPPORTED_ENGINE_MAJORS",
    "SUPPORTED_LANGUAGES",
    "TRANSPORT_RECEIPT_SCHEMA",
    "BulkProjection",
    "ElasticsearchProjectionError",
    "FullCorpusProjection",
    "OneShotElasticsearchProjectionClient",
    "ProjectionTransport",
    "ProjectionTransportResponse",
    "assess_projection_state",
    "build_bulk_projection",
    "build_eligible_inventory_receipt",
    "build_full_corpus_projection",
    "build_index_contract",
    "build_index_document",
    "build_rebuild_plan",
    "validate_index_document",
    "validate_full_corpus_projection",
    "validate_rebuild_plan",
]
