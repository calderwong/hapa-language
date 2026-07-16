"""Local, provenance-closed evidence indexes for expression discovery.

This module owns the M8 evidence substrate.  It is deliberately narrower than
the Card plane: lexical senses, usage attestations, and concept-alignment edges
are immutable source observations in a rebuildable SQLite index.  They are not
Hapa events, linguistic truth, community review, or teaching knowledge.

Two execution modes are explicit:

``production``
    Every record must bind an acquired, pinned source in the canonical evidence
    catalog.  The current catalog has no acquired lexical or usage source, so
    production discovery truthfully reports ``resource_gap`` and record ingest
    fails closed.

``synthetic_fixture``
    Bounded fixtures may exercise the complete algorithm.  Fixture records are
    permanently labeled non-linguistic, use a no-reuse rights plane, and can
    never become an expression opportunity or Card.

The implementation uses only the Python standard library and the existing Hapa
Language text-adapter and taxonomy contracts.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .evidence_catalog import (
    CORE_LANGUAGES,
    EVIDENCE_ROLES,
    catalog_digest,
    validate_evidence_source_catalog,
)
from .language_adapters import adapt_text
from .opportunity_taxonomy import DIRECTED_LANGUAGE_PAIRS


INDEX_APPLICATION_ID = 0x484C4D38  # ``HLM8``
INDEX_SCHEMA_VERSION = 1
INDEX_SCHEMA_ID = "hapa.language.opportunity-evidence-index.v1"
CATALOG_EVIDENCE_SCHEMA = "hapa.language.evidence-catalog-completion.v1"
READINESS_SCHEMA = "hapa.language.discovery-readiness.v1"
SOURCE_BINDING_SCHEMA = "hapa.language.evidence-source-binding.v1"
ENTITY_PROFILE_SCHEMA = "hapa.language.evidence-entity-profile.v1"
LEXICAL_SENSE_SCHEMA = "hapa.language.lexical-sense-evidence.v1"
USAGE_EVIDENCE_SCHEMA = "hapa.language.usage-evidence.v1"
ALIGNMENT_EDGE_SCHEMA = "hapa.language.concept-alignment-edge.v1"
FREQUENCY_OBSERVATION_SCHEMA = "hapa.language.usage-frequency-observation.v1"
DISPERSION_OBSERVATION_SCHEMA = "hapa.language.usage-dispersion-observation.v1"

EXECUTION_MODES = ("production", "synthetic_fixture")
SOURCE_ROLES = (
    "lexical_sense",
    "monolingual_usage",
    "parallel_context",
    "morphology",
    "annotation",
)
RIGHTS_STATUSES = (
    "catalog_closed_single",
    "record_rights_verified",
    "fixture_only_no_reuse",
)
ENTITY_KINDS = (
    "lexical_entry",
    "usage_context",
    "lexical_mapping",
    "multiword_expression",
    "morphological_construction",
    "encyclopedia_entity",
    "proper_name",
    "person",
    "organization",
    "place",
    "file",
    "category",
    "template",
    "redirect",
    "disambiguation",
    "list",
    "markup_artifact",
    "unknown",
)
NAMESPACE_STATUSES = (
    "verified_main",
    "verified_non_main",
    "unknown",
    "not_applicable",
)
ARTIFACT_FLAGS = (
    "extraction_error",
    "truncated",
    "markup_fragment",
    "identifier_only",
    "mojibake",
    "control_character",
    "url_only",
    "unresolved_redirect",
)
MULTIWORD_STATUSES = (
    "single_lexeme",
    "lexicalized_mwe",
    "multiword_unresolved",
    "not_applicable",
)
MORPHOLOGY_STATUSES = (
    "explicit_source_analysis",
    "unavailable_not_inferred",
    "not_applicable",
)
USAGE_BRANCHES = (
    "exact_lexeme",
    "lexicalized_mwe",
    "productive_morphology_or_grammar",
    "free_paraphrase",
    "borrowing_or_transliteration",
    "culture_referential_lacuna",
)
ALIGNMENT_RELATIONSHIPS = (
    "exact",
    "broader",
    "narrower",
    "partial_overlap",
    "target_colexifies_senses",
    "analogous",
    "disputed",
    "non_equivalent",
)
ALIGNMENT_SUPPORT_KINDS = ("target_realization", "counterevidence")
GENERATOR_FAMILY_IDS = (
    "direct_asymmetry",
    "cycle_asymmetry",
    "sense_split_merge_colexification",
    "hypernym_mismatch",
    "mwe_paraphrase_compression",
    "morphology_syntax",
    "translation_entropy",
    "local_embedding_csls_stability",
)
GENERATOR_FAMILY_STATUSES = (
    "evaluated_signal",
    "evaluated_no_signal",
    "synthetic_fixture_signal",
    "synthetic_fixture_no_signal",
    "unavailable_resource_gap",
)

MAX_TEXT_CODEPOINTS = 16_384
MAX_CONTEXT_CODEPOINTS = 65_536
DEFAULT_INGEST_LIMIT = 1_000
MAX_INGEST_LIMIT = 10_000
DEFAULT_QUERY_LIMIT = 100
MAX_QUERY_LIMIT = 500
MAX_GRAPH_DEPTH = 4
MAX_GRAPH_NODES = 500
MAX_GRAPH_EDGES = 1_000

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


class OpportunityEvidenceError(ValueError):
    """Stable, path-bearing rejection at the M8 evidence boundary."""

    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__("%s at %s: %s" % (code, path, message))
        self.code = code
        self.path = path


def _fail(code: str, path: str, message: str) -> None:
    raise OpportunityEvidenceError(code, path, message)


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8", "strict")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise OpportunityEvidenceError(
            "canonical_json", "$", "value must be finite UTF-8 JSON"
        ) from exc


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _record_digest(domain: str, value: Mapping[str, Any]) -> str:
    marker = domain.encode("ascii")
    payload = _canonical_json(dict(value))
    digest = hashlib.sha256()
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)
    return digest.hexdigest()


def _stable_id(kind: str, *parts: str) -> str:
    digest = hashlib.sha256()
    marker = ("hapa.language.%s.v1" % kind).encode("ascii")
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    for part in parts:
        value = _text(part, "$.identity_part", max_length=MAX_CONTEXT_CODEPOINTS)
        encoded = value.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return "hapa.language.%s:%s" % (kind, digest.hexdigest())


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("type", path, "must be an object")
    return value


def _closed(value: Mapping[str, Any], fields: Sequence[str], path: str) -> None:
    expected = set(fields)
    missing = sorted(expected - set(value))
    extra = sorted(set(value) - expected)
    if missing:
        _fail("required", path, "missing %s" % ", ".join(missing))
    if extra:
        _fail("unknown_field", path, "unknown %s" % ", ".join(extra))


def _text(
    value: Any,
    path: str,
    *,
    max_length: int = MAX_TEXT_CODEPOINTS,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        _fail("text", path, "must be %sUTF-8 text" % ("" if allow_empty else "non-empty "))
    if len(value) > max_length:
        _fail("bounded_text", path, "exceeds %d code points" % max_length)
    if "\x00" in value:
        _fail("text", path, "must not contain NUL")
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise OpportunityEvidenceError("utf8", path, "must be Unicode scalar text") from exc
    return value


def _identifier(value: Any, path: str) -> str:
    selected = _text(value, path, max_length=256)
    if _ID_RE.fullmatch(selected) is None:
        _fail("identifier", path, "must be a bounded canonical identifier")
    return selected


def _digest(value: Any, path: str) -> str:
    selected = _text(value, path, max_length=64)
    if _DIGEST_RE.fullmatch(selected) is None:
        _fail("digest", path, "must be a lowercase SHA-256 digest")
    return selected


def _enum(value: Any, allowed: Sequence[str], path: str) -> str:
    selected = _text(value, path, max_length=128)
    if selected not in allowed:
        _fail("enum", path, "has an unsupported value")
    return selected


def _integer(
    value: Any,
    path: str,
    *,
    minimum: int = 0,
    maximum: int = 2_147_483_647,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        _fail("range", path, "must be an integer from %d to %d" % (minimum, maximum))
    return value


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail("boolean", path, "must be boolean")
    return value


def _strings(
    value: Any,
    path: str,
    *,
    allowed: Optional[Sequence[str]] = None,
    max_items: int = 128,
) -> List[str]:
    if not isinstance(value, list) or len(value) > max_items:
        _fail("array", path, "must be an array with at most %d items" % max_items)
    result = [
        _text(item, "%s[%d]" % (path, index), max_length=512)
        for index, item in enumerate(value)
    ]
    if len(result) != len(set(result)):
        _fail("unique", path, "must not contain duplicates")
    if allowed is not None and not set(result).issubset(set(allowed)):
        _fail("enum", path, "contains an unsupported value")
    return sorted(result)


def _extensions(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    # Canonicalization is both a finiteness check and a recursion/UTF-8 bound.
    encoded = _canonical_json(dict(item))
    if len(encoded) > 65_536:
        _fail("bounded_extensions", path, "exceeds 65536 encoded bytes")
    return copy.deepcopy(dict(item))


def _language(value: Any, path: str) -> str:
    selected = _enum(value, CORE_LANGUAGES, path)
    return selected


def _bounded_limit(value: Any, *, maximum: int = MAX_QUERY_LIMIT) -> int:
    return _integer(value, "$.limit", minimum=1, maximum=maximum)


def unavailable_generator_family_statuses(reason: str) -> List[Dict[str, Any]]:
    """Return the exact eight-family closure with no invented model score."""

    detail = _text(reason, "$.reason", max_length=1024)
    return [
        {
            "family_id": family_id,
            "status": "unavailable_resource_gap",
            "signal_ids": [],
            "signal_count": 0,
            "metric_basis_points": None,
            "model_score": None,
            "reason": (
                "no local embedding model/index or CSLS stability run is available"
                if family_id == "local_embedding_csls_stability"
                else detail
            ),
        }
        for family_id in GENERATOR_FAMILY_IDS
    ]


def build_catalog_completion_evidence(catalog: Any) -> Dict[str, Any]:
    """Return deterministic completion evidence for the closed source catalog.

    Completion here means the *catalog contract* is closed, not that its planned
    sources have been acquired.  The output explicitly records that discovery is
    not production-ready.
    """

    normalized = validate_evidence_source_catalog(catalog)
    acquired = sorted(
        source["source_id"]
        for source in normalized["sources"]
        if source["acquisition_status"] == "acquired_verified"
    )
    unavailable = sorted(
        source["source_id"]
        for source in normalized["sources"]
        if source["acquisition_status"] != "acquired_verified"
    )
    evidence = {
        "schema_version": CATALOG_EVIDENCE_SCHEMA,
        "catalog_id": normalized["catalog_id"],
        "catalog_sha256": catalog_digest(normalized),
        "reviewed_on": normalized["reviewed_on"],
        "language_count": len(normalized["languages"]),
        "role_count": len(normalized["roles"]),
        "coverage_cell_count": len(normalized["languages"]) * len(normalized["roles"]),
        "directed_pair_count": len(DIRECTED_LANGUAGE_PAIRS),
        "source_count": len(normalized["sources"]),
        "generator_family_count": len(GENERATOR_FAMILY_IDS),
        "generator_family_ids": list(GENERATOR_FAMILY_IDS),
        "acquired_source_ids": acquired,
        "unavailable_source_ids": unavailable,
        "wikidict_seed_only": acquired == ["wikidict-legacy-core-six"],
        "lexical_sources_ready": False,
        "usage_sources_ready": False,
        "production_discovery_ready": False,
        "production_outcome": "resource_gap",
        "network_used": False,
        "truth_status": "catalog_complete_sources_explicitly_unavailable",
        "candidate_count": 0,
        "accepted_for_teaching": False,
        "publication_side_effect": False,
    }
    evidence["evidence_sha256"] = _record_digest(
        "hapa.language.evidence-catalog-completion.v1", evidence
    )
    return evidence


def build_production_readiness_report(catalog: Any) -> Dict[str, Any]:
    """Return one typed, non-promoting readiness result for every direction."""

    normalized = validate_evidence_source_catalog(catalog)
    digest = catalog_digest(normalized)
    directions: List[Dict[str, Any]] = []
    for source_language, target_language in DIRECTED_LANGUAGE_PAIRS:
        missing_roles = []
        source_lexical_state = normalized["coverage"][source_language]["lexical_sense"]
        target_lexical_state = normalized["coverage"][target_language]["lexical_sense"]
        target_usage_state = normalized["coverage"][target_language]["monolingual_usage"]
        if source_lexical_state != "acquired_verified":
            missing_roles.append("source_lexical_sense")
        if target_lexical_state != "acquired_verified":
            missing_roles.append("target_lexical_sense")
        if target_usage_state != "acquired_verified":
            missing_roles.append("target_monolingual_usage")
        direction_id = _stable_id(
            "discovery-resource-gap", digest, source_language, target_language
        )
        directions.append(
            {
                "direction_id": direction_id,
                "source_language": source_language,
                "target_language": target_language,
                "source_lexical_state": source_lexical_state,
                "target_lexical_state": target_lexical_state,
                "target_usage_state": target_usage_state,
                "missing_roles": sorted(missing_roles),
                "generator_families": unavailable_generator_family_statuses(
                    "independent lexical and usage inputs are unavailable"
                ),
                "status": "resource_gap",
                "route": "data_repair",
                "candidate_count": 0,
                "lexical_absence_claimed": False,
                "inexpressibility_claimed": False,
            }
        )
    report = {
        "schema_version": READINESS_SCHEMA,
        "catalog_id": normalized["catalog_id"],
        "catalog_sha256": digest,
        "mode": "production",
        "languages": list(CORE_LANGUAGES),
        "direction_count": len(directions),
        "directions": directions,
        "status": "resource_gap",
        "route": "data_repair",
        "candidate_count": 0,
        "network_used": False,
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_side_effect": False,
        "truth_status": "production_sources_unavailable_no_linguistic_claim",
    }
    report["report_sha256"] = _record_digest(
        "hapa.language.discovery-readiness.v1", report
    )
    return report


def validate_entity_profile(value: Any, path: str = "$") -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "source_entity_id",
        "entity_kind",
        "namespace_status",
        "numeric_namespace",
        "artifact_flags",
    )
    _closed(item, fields, path)
    if item["schema_version"] != ENTITY_PROFILE_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    namespace_status = _enum(
        item["namespace_status"], NAMESPACE_STATUSES, "%s.namespace_status" % path
    )
    numeric_namespace = item["numeric_namespace"]
    if numeric_namespace is not None:
        numeric_namespace = _integer(
            numeric_namespace, "%s.numeric_namespace" % path, minimum=0, maximum=1_000_000
        )
    if namespace_status == "verified_main" and numeric_namespace != 0:
        _fail("namespace", path, "verified main namespace requires numeric namespace 0")
    if namespace_status == "verified_non_main" and (
        numeric_namespace is None or numeric_namespace == 0
    ):
        _fail("namespace", path, "verified non-main namespace requires a positive number")
    if namespace_status in {"unknown", "not_applicable"} and numeric_namespace is not None:
        _fail("namespace", path, "unknown/not-applicable namespace must not invent a number")
    return {
        "schema_version": ENTITY_PROFILE_SCHEMA,
        "source_entity_id": _identifier(
            item["source_entity_id"], "%s.source_entity_id" % path
        ),
        "entity_kind": _enum(item["entity_kind"], ENTITY_KINDS, "%s.entity_kind" % path),
        "namespace_status": namespace_status,
        "numeric_namespace": numeric_namespace,
        "artifact_flags": _strings(
            item["artifact_flags"],
            "%s.artifact_flags" % path,
            allowed=ARTIFACT_FLAGS,
            max_items=len(ARTIFACT_FLAGS),
        ),
    }


def make_entity_profile(
    source_entity_id: str,
    entity_kind: str,
    *,
    namespace_status: str = "not_applicable",
    numeric_namespace: Optional[int] = None,
    artifact_flags: Sequence[str] = (),
) -> Dict[str, Any]:
    return validate_entity_profile(
        {
            "schema_version": ENTITY_PROFILE_SCHEMA,
            "source_entity_id": source_entity_id,
            "entity_kind": entity_kind,
            "namespace_status": namespace_status,
            "numeric_namespace": numeric_namespace,
            "artifact_flags": list(artifact_flags),
        }
    )


def validate_source_binding(
    value: Any,
    *,
    expected_roles: Sequence[str],
    language: str,
    mode: str,
    source_catalog: Optional[Mapping[str, Any]],
    path: str = "$",
) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "source_id",
        "source_revision",
        "artifact_sha256",
        "record_locator",
        "independence_key",
        "source_role",
        "acquisition_status",
        "license_plane",
        "license_expression",
        "rights_status",
        "attribution",
        "export_policy",
        "backup_policy",
        "network_used",
    )
    _closed(item, fields, path)
    if item["schema_version"] != SOURCE_BINDING_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    selected_mode = _enum(mode, EXECUTION_MODES, "$.mode")
    selected_language = _language(language, "$.language")
    role = _enum(item["source_role"], SOURCE_ROLES, "%s.source_role" % path)
    if role not in expected_roles:
        _fail("source_role", "%s.source_role" % path, "does not serve this record type")
    source_id = _identifier(item["source_id"], "%s.source_id" % path)
    source_revision = _identifier(item["source_revision"], "%s.source_revision" % path)
    artifact_sha256 = _digest(item["artifact_sha256"], "%s.artifact_sha256" % path)
    acquisition = _enum(
        item["acquisition_status"],
        ("acquired_verified", "fixture_only"),
        "%s.acquisition_status" % path,
    )
    rights_status = _enum(item["rights_status"], RIGHTS_STATUSES, "%s.rights_status" % path)
    network_used = _boolean(item["network_used"], "%s.network_used" % path)
    if network_used:
        _fail("offline_boundary", "%s.network_used" % path, "query/index records must be local")
    normalized = {
        "schema_version": SOURCE_BINDING_SCHEMA,
        "source_id": source_id,
        "source_revision": source_revision,
        "artifact_sha256": artifact_sha256,
        "record_locator": _text(
            item["record_locator"], "%s.record_locator" % path, max_length=2048
        ),
        "independence_key": _identifier(
            item["independence_key"], "%s.independence_key" % path
        ),
        "source_role": role,
        "acquisition_status": acquisition,
        "license_plane": _identifier(item["license_plane"], "%s.license_plane" % path),
        "license_expression": _text(
            item["license_expression"], "%s.license_expression" % path, max_length=1024
        ),
        "rights_status": rights_status,
        "attribution": _text(item["attribution"], "%s.attribution" % path, max_length=4096),
        "export_policy": _text(
            item["export_policy"], "%s.export_policy" % path, max_length=128
        ),
        "backup_policy": _text(
            item["backup_policy"], "%s.backup_policy" % path, max_length=128
        ),
        "network_used": False,
    }
    if selected_mode == "synthetic_fixture":
        expected = {
            "source_id_prefix": "fixture:",
            "acquisition_status": "fixture_only",
            "license_plane": "synthetic_fixture_no_reuse",
            "rights_status": "fixture_only_no_reuse",
            "export_policy": "never",
            "backup_policy": "test_only",
        }
        if not source_id.startswith(expected["source_id_prefix"]):
            _fail("fixture_boundary", "%s.source_id" % path, "must use the fixture namespace")
        for field in (
            "acquisition_status",
            "license_plane",
            "rights_status",
            "export_policy",
            "backup_policy",
        ):
            if normalized[field] != expected[field]:
                _fail("fixture_boundary", "%s.%s" % (path, field), "has an unsafe fixture value")
        return normalized

    if source_catalog is None:
        _fail("source_catalog", path, "production records require the validated local catalog")
    catalog = validate_evidence_source_catalog(source_catalog)
    source = next(
        (candidate for candidate in catalog["sources"] if candidate["source_id"] == source_id),
        None,
    )
    if source is None:
        _fail("source_unknown", "%s.source_id" % path, "is not in the closed source catalog")
    if source["acquisition_status"] != "acquired_verified":
        _fail("source_unavailable", "%s.source_id" % path, "is explicit evidence debt")
    if role not in source["roles"] or selected_language not in source["languages"]:
        _fail("source_scope", path, "source does not cover this role and language")
    if source["version"]["value"] != source_revision:
        _fail("source_revision", "%s.source_revision" % path, "does not match the catalog pin")
    if source["digest"]["value"] != artifact_sha256:
        _fail("source_digest", "%s.artifact_sha256" % path, "does not match the catalog pin")
    if source["license_plane"] != normalized["license_plane"]:
        _fail("rights", "%s.license_plane" % path, "does not match source custody")
    license_record = source["license"]
    if license_record["status"] == "verified_single":
        if rights_status != "catalog_closed_single":
            _fail("rights", "%s.rights_status" % path, "must use catalog-closed rights")
    elif rights_status != "record_rights_verified":
        _fail("rights", "%s.rights_status" % path, "mixed rights require record closure")
    if normalized["license_expression"] != license_record["expression"]:
        _fail("rights", "%s.license_expression" % path, "must retain the catalog expression")
    if normalized["export_policy"] != license_record["export_policy"]:
        _fail("rights", "%s.export_policy" % path, "must retain the catalog export gate")
    if normalized["backup_policy"] != license_record["local_backup_policy"]:
        _fail("rights", "%s.backup_policy" % path, "must retain the catalog backup gate")
    if acquisition != "acquired_verified":
        _fail("source_unavailable", "%s.acquisition_status" % path, "must be acquired and verified")
    return normalized


def make_fixture_source_binding(
    source_id: str,
    source_role: str,
    independence_key: str,
    *,
    source_revision: str = "fixture:v1",
    artifact_sha256: Optional[str] = None,
    record_locator: str = "fixture:record:1",
) -> Dict[str, Any]:
    """Create an unmistakably synthetic, no-reuse source binding."""

    if artifact_sha256 is None:
        artifact_sha256 = _sha256(
            (source_id + "\x00" + source_revision).encode("utf-8")
        )
    value = {
        "schema_version": SOURCE_BINDING_SCHEMA,
        "source_id": source_id,
        "source_revision": source_revision,
        "artifact_sha256": artifact_sha256,
        "record_locator": record_locator,
        "independence_key": independence_key,
        "source_role": source_role,
        "acquisition_status": "fixture_only",
        "license_plane": "synthetic_fixture_no_reuse",
        "license_expression": "synthetic fixture; no linguistic or reuse claim",
        "rights_status": "fixture_only_no_reuse",
        "attribution": "Hapa Language deterministic synthetic test fixture",
        "export_policy": "never",
        "backup_policy": "test_only",
        "network_used": False,
    }
    # A language is not intrinsic to a fixture binding; validation occurs when
    # the binding is attached to a record.
    return copy.deepcopy(value)


def _truth_status(mode: str) -> str:
    if mode == "synthetic_fixture":
        return "synthetic_fixture_not_linguistic_evidence"
    return "source_observation_not_hapa_truth"


def _sense_identity(value: Mapping[str, Any]) -> str:
    binding = value["source_binding"]
    return _stable_id(
        "lexical-sense",
        binding["source_id"],
        binding["source_revision"],
        value["source_native_id"],
        value["sense_version"],
        value["language"],
        value["part_of_speech"],
        value["scope_id"],
    )


def validate_lexical_sense_record(
    value: Any,
    *,
    mode: str,
    source_catalog: Optional[Mapping[str, Any]] = None,
    path: str = "$",
) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "sense_id",
        "source_native_id",
        "sense_version",
        "language",
        "lemma_text",
        "part_of_speech",
        "definition_text",
        "scope_id",
        "register_scope",
        "region_scope",
        "community_scope",
        "time_scope",
        "multiword_status",
        "morphology_status",
        "culture_scope",
        "semantic_features",
        "source_binding",
        "entity_profile",
        "lemma_adapter",
        "definition_sha256",
        "truth_status",
        "extensions",
    )
    _closed(item, fields, path)
    selected_mode = _enum(mode, EXECUTION_MODES, "$.mode")
    if item["schema_version"] != LEXICAL_SENSE_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    language = _language(item["language"], "%s.language" % path)
    lemma = _text(item["lemma_text"], "%s.lemma_text" % path)
    definition = _text(
        item["definition_text"], "%s.definition_text" % path, max_length=MAX_CONTEXT_CODEPOINTS
    )
    binding = validate_source_binding(
        item["source_binding"],
        expected_roles=("lexical_sense",),
        language=language,
        mode=selected_mode,
        source_catalog=source_catalog,
        path="%s.source_binding" % path,
    )
    supplied_adapter = _mapping(item["lemma_adapter"], "%s.lemma_adapter" % path)
    supplied_variants = supplied_adapter.get("explicit_variants")
    if not isinstance(supplied_variants, list):
        _fail("adapter_drift", "%s.lemma_adapter" % path, "explicit variant list is missing")
    variant_inputs = []
    for index, variant in enumerate(supplied_variants):
        variant_item = _mapping(
            variant, "%s.lemma_adapter.explicit_variants[%d]" % (path, index)
        )
        for field in ("text", "relation", "evidence_id"):
            if field not in variant_item:
                _fail("adapter_drift", "%s.lemma_adapter" % path, "variant evidence is incomplete")
        variant_inputs.append(
            {
                "text": variant_item["text"],
                "relation": variant_item["relation"],
                "evidence_id": variant_item["evidence_id"],
            }
        )
    expected_adapter = adapt_text(
        language, lemma, explicit_variants=variant_inputs
    )
    if item["lemma_adapter"] != expected_adapter:
        _fail("adapter_drift", "%s.lemma_adapter" % path, "must equal the exact core adapter projection")
    if item["definition_sha256"] != _sha256(definition.encode("utf-8")):
        _fail("definition_digest", "%s.definition_sha256" % path, "does not bind exact definition text")
    normalized = {
        "schema_version": LEXICAL_SENSE_SCHEMA,
        "sense_id": _identifier(item["sense_id"], "%s.sense_id" % path),
        "source_native_id": _identifier(
            item["source_native_id"], "%s.source_native_id" % path
        ),
        "sense_version": _identifier(item["sense_version"], "%s.sense_version" % path),
        "language": language,
        "lemma_text": lemma,
        "part_of_speech": _text(
            item["part_of_speech"], "%s.part_of_speech" % path, max_length=128
        ),
        "definition_text": definition,
        "scope_id": _identifier(item["scope_id"], "%s.scope_id" % path),
        "register_scope": _text(
            item["register_scope"], "%s.register_scope" % path, max_length=256
        ),
        "region_scope": _text(
            item["region_scope"], "%s.region_scope" % path, max_length=256
        ),
        "community_scope": _text(
            item["community_scope"], "%s.community_scope" % path, max_length=256
        ),
        "time_scope": _text(item["time_scope"], "%s.time_scope" % path, max_length=256),
        "multiword_status": _enum(
            item["multiword_status"], MULTIWORD_STATUSES, "%s.multiword_status" % path
        ),
        "morphology_status": _enum(
            item["morphology_status"], MORPHOLOGY_STATUSES, "%s.morphology_status" % path
        ),
        "culture_scope": _text(
            item["culture_scope"], "%s.culture_scope" % path, max_length=512
        ),
        "semantic_features": _strings(
            item["semantic_features"], "%s.semantic_features" % path, max_items=128
        ),
        "source_binding": binding,
        "entity_profile": validate_entity_profile(
            item["entity_profile"], "%s.entity_profile" % path
        ),
        "lemma_adapter": copy.deepcopy(expected_adapter),
        "definition_sha256": _digest(
            item["definition_sha256"], "%s.definition_sha256" % path
        ),
        "truth_status": _text(item["truth_status"], "%s.truth_status" % path),
        "extensions": _extensions(item["extensions"], "%s.extensions" % path),
    }
    if normalized["truth_status"] != _truth_status(selected_mode):
        _fail("truth_status", "%s.truth_status" % path, "does not match execution mode")
    expected_id = _sense_identity(normalized)
    if normalized["sense_id"] != expected_id:
        _fail("sense_identity", "%s.sense_id" % path, "must bind source, version, POS, and scope")
    return normalized


def make_lexical_sense_record(
    *,
    mode: str,
    source_native_id: str,
    sense_version: str,
    language: str,
    lemma_text: str,
    part_of_speech: str,
    definition_text: str,
    scope_id: str,
    source_binding: Mapping[str, Any],
    entity_profile: Mapping[str, Any],
    register_scope: str = "unspecified",
    region_scope: str = "unspecified",
    community_scope: str = "unspecified",
    time_scope: str = "unspecified",
    multiword_status: str = "single_lexeme",
    morphology_status: str = "unavailable_not_inferred",
    culture_scope: str = "not_applicable",
    semantic_features: Sequence[str] = (),
    explicit_variants: Sequence[Mapping[str, Any]] = (),
    extensions: Optional[Mapping[str, Any]] = None,
    source_catalog: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "schema_version": LEXICAL_SENSE_SCHEMA,
        "sense_id": "placeholder",
        "source_native_id": source_native_id,
        "sense_version": sense_version,
        "language": language,
        "lemma_text": lemma_text,
        "part_of_speech": part_of_speech,
        "definition_text": definition_text,
        "scope_id": scope_id,
        "register_scope": register_scope,
        "region_scope": region_scope,
        "community_scope": community_scope,
        "time_scope": time_scope,
        "multiword_status": multiword_status,
        "morphology_status": morphology_status,
        "culture_scope": culture_scope,
        "semantic_features": list(semantic_features),
        "source_binding": copy.deepcopy(dict(source_binding)),
        "entity_profile": copy.deepcopy(dict(entity_profile)),
        "lemma_adapter": adapt_text(
            language, lemma_text, explicit_variants=explicit_variants
        ),
        "definition_sha256": _sha256(definition_text.encode("utf-8")),
        "truth_status": _truth_status(mode),
        "extensions": copy.deepcopy(dict(extensions or {})),
    }
    # Validate all identity inputs before deriving the public ID.
    record["sense_id"] = _sense_identity(record)
    return validate_lexical_sense_record(
        record, mode=mode, source_catalog=source_catalog
    )


def validate_frequency_observation(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate raw bounded counts without inventing comparable frequency."""

    item = _mapping(value, path)
    fields = (
        "schema_version",
        "status",
        "occurrence_count",
        "token_denominator",
        "document_denominator",
        "source_scope_id",
        "measure",
        "comparable_across_languages",
    )
    _closed(item, fields, path)
    if item["schema_version"] != FREQUENCY_OBSERVATION_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    status = _enum(
        item["status"], ("observed_source_bounded", "unavailable"), "%s.status" % path
    )
    occurrence = item["occurrence_count"]
    tokens = item["token_denominator"]
    documents = item["document_denominator"]
    if status == "unavailable":
        if any(value is not None for value in (occurrence, tokens, documents)):
            _fail("frequency", path, "unavailable frequency cannot invent counts")
        if item["measure"] != "unavailable":
            _fail("frequency", "%s.measure" % path, "must remain unavailable")
    else:
        occurrence = _integer(
            occurrence, "%s.occurrence_count" % path, maximum=9_223_372_036_854_775_807
        )
        tokens = _integer(
            tokens, "%s.token_denominator" % path, minimum=1, maximum=9_223_372_036_854_775_807
        )
        documents = _integer(
            documents,
            "%s.document_denominator" % path,
            minimum=1,
            maximum=9_223_372_036_854_775_807,
        )
        if occurrence > tokens:
            _fail("frequency", path, "occurrence count cannot exceed the token denominator")
        if item["measure"] != "raw_occurrences_and_denominators":
            _fail("frequency", "%s.measure" % path, "must expose raw counts only")
    if _boolean(
        item["comparable_across_languages"], "%s.comparable_across_languages" % path
    ):
        _fail("frequency", path, "raw corpus counts are not cross-language comparable")
    return {
        "schema_version": FREQUENCY_OBSERVATION_SCHEMA,
        "status": status,
        "occurrence_count": occurrence,
        "token_denominator": tokens,
        "document_denominator": documents,
        "source_scope_id": _identifier(
            item["source_scope_id"], "%s.source_scope_id" % path
        ),
        "measure": _text(item["measure"], "%s.measure" % path, max_length=128),
        "comparable_across_languages": False,
    }


def make_frequency_observation(
    source_scope_id: str,
    *,
    occurrence_count: Optional[int] = None,
    token_denominator: Optional[int] = None,
    document_denominator: Optional[int] = None,
) -> Dict[str, Any]:
    available = all(
        value is not None
        for value in (occurrence_count, token_denominator, document_denominator)
    )
    if not available and any(
        value is not None
        for value in (occurrence_count, token_denominator, document_denominator)
    ):
        _fail("frequency", "$", "frequency counts are all-or-none")
    return validate_frequency_observation(
        {
            "schema_version": FREQUENCY_OBSERVATION_SCHEMA,
            "status": "observed_source_bounded" if available else "unavailable",
            "occurrence_count": occurrence_count,
            "token_denominator": token_denominator,
            "document_denominator": document_denominator,
            "source_scope_id": source_scope_id,
            "measure": "raw_occurrences_and_denominators" if available else "unavailable",
            "comparable_across_languages": False,
        }
    )


def validate_dispersion_observation(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate raw document/partition dispersion without a fake universal score."""

    item = _mapping(value, path)
    fields = (
        "schema_version",
        "status",
        "document_hit_count",
        "document_count",
        "partition_hit_count",
        "partition_count",
        "partition_dimension",
        "source_scope_id",
        "measure",
        "comparable_across_languages",
    )
    _closed(item, fields, path)
    if item["schema_version"] != DISPERSION_OBSERVATION_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    status = _enum(
        item["status"], ("observed_source_bounded", "unavailable"), "%s.status" % path
    )
    values = [
        item["document_hit_count"],
        item["document_count"],
        item["partition_hit_count"],
        item["partition_count"],
    ]
    dimension = _enum(
        item["partition_dimension"],
        ("document", "domain", "region", "time", "mixed", "unavailable"),
        "%s.partition_dimension" % path,
    )
    if status == "unavailable":
        if any(value is not None for value in values) or dimension != "unavailable":
            _fail("dispersion", path, "unavailable dispersion cannot invent counts/dimensions")
        if item["measure"] != "unavailable":
            _fail("dispersion", "%s.measure" % path, "must remain unavailable")
        normalized_values: List[Optional[int]] = [None, None, None, None]
    else:
        normalized_values = [
            _integer(
                value,
                "%s.%s" % (
                    path,
                    (
                        "document_hit_count",
                        "document_count",
                        "partition_hit_count",
                        "partition_count",
                    )[index],
                ),
                minimum=(1 if index in (1, 3) else 0),
                maximum=9_223_372_036_854_775_807,
            )
            for index, value in enumerate(values)
        ]
        if normalized_values[0] > normalized_values[1]:
            _fail("dispersion", path, "document hits cannot exceed documents")
        if normalized_values[2] > normalized_values[3]:
            _fail("dispersion", path, "partition hits cannot exceed partitions")
        if dimension == "unavailable":
            _fail("dispersion", "%s.partition_dimension" % path, "must name the partition basis")
        if item["measure"] != "raw_counts_only_no_cross_corpus_comparison":
            _fail("dispersion", "%s.measure" % path, "must expose raw counts only")
    if _boolean(
        item["comparable_across_languages"], "%s.comparable_across_languages" % path
    ):
        _fail("dispersion", path, "raw corpus dispersion is not cross-language comparable")
    return {
        "schema_version": DISPERSION_OBSERVATION_SCHEMA,
        "status": status,
        "document_hit_count": normalized_values[0],
        "document_count": normalized_values[1],
        "partition_hit_count": normalized_values[2],
        "partition_count": normalized_values[3],
        "partition_dimension": dimension,
        "source_scope_id": _identifier(
            item["source_scope_id"], "%s.source_scope_id" % path
        ),
        "measure": _text(item["measure"], "%s.measure" % path, max_length=128),
        "comparable_across_languages": False,
    }


def make_dispersion_observation(
    source_scope_id: str,
    *,
    document_hit_count: Optional[int] = None,
    document_count: Optional[int] = None,
    partition_hit_count: Optional[int] = None,
    partition_count: Optional[int] = None,
    partition_dimension: str = "unavailable",
) -> Dict[str, Any]:
    counts = (
        document_hit_count,
        document_count,
        partition_hit_count,
        partition_count,
    )
    available = all(value is not None for value in counts)
    if not available and any(value is not None for value in counts):
        _fail("dispersion", "$", "dispersion counts are all-or-none")
    return validate_dispersion_observation(
        {
            "schema_version": DISPERSION_OBSERVATION_SCHEMA,
            "status": "observed_source_bounded" if available else "unavailable",
            "document_hit_count": document_hit_count,
            "document_count": document_count,
            "partition_hit_count": partition_hit_count,
            "partition_count": partition_count,
            "partition_dimension": partition_dimension if available else "unavailable",
            "source_scope_id": source_scope_id,
            "measure": (
                "raw_counts_only_no_cross_corpus_comparison"
                if available
                else "unavailable"
            ),
            "comparable_across_languages": False,
        }
    )


def _usage_identity(value: Mapping[str, Any]) -> str:
    binding = value["source_binding"]
    return _stable_id(
        "usage-evidence",
        binding["source_id"],
        binding["source_revision"],
        value["source_native_id"],
        value["sense_id"],
        value["language"],
        value["expression_text"],
        str(value["match_start"]),
        str(value["match_end"]),
        value["usage_branch"],
    )


def validate_usage_evidence_record(
    value: Any,
    *,
    mode: str,
    source_catalog: Optional[Mapping[str, Any]] = None,
    path: str = "$",
) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "usage_id",
        "source_native_id",
        "language",
        "sense_id",
        "expression_text",
        "context_text",
        "match_start",
        "match_end",
        "usage_branch",
        "register_scope",
        "region_scope",
        "community_scope",
        "time_scope",
        "domain_scope",
        "medium_scope",
        "frequency_observation",
        "dispersion_observation",
        "source_binding",
        "entity_profile",
        "expression_adapter",
        "context_sha256",
        "truth_status",
        "extensions",
    )
    _closed(item, fields, path)
    selected_mode = _enum(mode, EXECUTION_MODES, "$.mode")
    if item["schema_version"] != USAGE_EVIDENCE_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    language = _language(item["language"], "%s.language" % path)
    expression = _text(item["expression_text"], "%s.expression_text" % path)
    context = _text(
        item["context_text"], "%s.context_text" % path, max_length=MAX_CONTEXT_CODEPOINTS
    )
    start = _integer(item["match_start"], "%s.match_start" % path, maximum=len(context))
    end = _integer(item["match_end"], "%s.match_end" % path, maximum=len(context))
    if end <= start or context[start:end] != expression:
        _fail("exact_match", path, "character offsets must select the exact expression text")
    binding = validate_source_binding(
        item["source_binding"],
        expected_roles=("monolingual_usage", "parallel_context"),
        language=language,
        mode=selected_mode,
        source_catalog=source_catalog,
        path="%s.source_binding" % path,
    )
    expected_adapter = adapt_text(language, expression)
    if item["expression_adapter"] != expected_adapter:
        _fail("adapter_drift", "%s.expression_adapter" % path, "must equal the exact core adapter projection")
    if item["context_sha256"] != _sha256(context.encode("utf-8")):
        _fail("context_digest", "%s.context_sha256" % path, "does not bind exact context text")
    normalized = {
        "schema_version": USAGE_EVIDENCE_SCHEMA,
        "usage_id": _identifier(item["usage_id"], "%s.usage_id" % path),
        "source_native_id": _identifier(
            item["source_native_id"], "%s.source_native_id" % path
        ),
        "language": language,
        "sense_id": _identifier(item["sense_id"], "%s.sense_id" % path),
        "expression_text": expression,
        "context_text": context,
        "match_start": start,
        "match_end": end,
        "usage_branch": _enum(
            item["usage_branch"], USAGE_BRANCHES, "%s.usage_branch" % path
        ),
        "register_scope": _text(
            item["register_scope"], "%s.register_scope" % path, max_length=256
        ),
        "region_scope": _text(
            item["region_scope"], "%s.region_scope" % path, max_length=256
        ),
        "community_scope": _text(
            item["community_scope"], "%s.community_scope" % path, max_length=256
        ),
        "time_scope": _text(item["time_scope"], "%s.time_scope" % path, max_length=256),
        "domain_scope": _text(
            item["domain_scope"], "%s.domain_scope" % path, max_length=256
        ),
        "medium_scope": _text(
            item["medium_scope"], "%s.medium_scope" % path, max_length=256
        ),
        "frequency_observation": validate_frequency_observation(
            item["frequency_observation"], "%s.frequency_observation" % path
        ),
        "dispersion_observation": validate_dispersion_observation(
            item["dispersion_observation"], "%s.dispersion_observation" % path
        ),
        "source_binding": binding,
        "entity_profile": validate_entity_profile(
            item["entity_profile"], "%s.entity_profile" % path
        ),
        "expression_adapter": copy.deepcopy(expected_adapter),
        "context_sha256": _digest(item["context_sha256"], "%s.context_sha256" % path),
        "truth_status": _text(item["truth_status"], "%s.truth_status" % path),
        "extensions": _extensions(item["extensions"], "%s.extensions" % path),
    }
    if normalized["truth_status"] != _truth_status(selected_mode):
        _fail("truth_status", "%s.truth_status" % path, "does not match execution mode")
    expected_id = _usage_identity(normalized)
    if normalized["usage_id"] != expected_id:
        _fail("usage_identity", "%s.usage_id" % path, "must bind source, sense, branch, and exact span")
    return normalized


def make_usage_evidence_record(
    *,
    mode: str,
    source_native_id: str,
    language: str,
    sense_id: str,
    expression_text: str,
    context_text: str,
    match_start: int,
    match_end: int,
    usage_branch: str,
    source_binding: Mapping[str, Any],
    entity_profile: Mapping[str, Any],
    register_scope: str = "unspecified",
    region_scope: str = "unspecified",
    community_scope: str = "unspecified",
    time_scope: str = "unspecified",
    domain_scope: str = "unspecified",
    medium_scope: str = "written",
    frequency_observation: Optional[Mapping[str, Any]] = None,
    dispersion_observation: Optional[Mapping[str, Any]] = None,
    extensions: Optional[Mapping[str, Any]] = None,
    source_catalog: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    if frequency_observation is None:
        frequency_observation = make_frequency_observation(
            "fixture:frequency:%s" % source_native_id,
            occurrence_count=1,
            token_denominator=1,
            document_denominator=1,
        ) if mode == "synthetic_fixture" else make_frequency_observation(
            "production:frequency-unavailable:%s" % source_native_id
        )
    if dispersion_observation is None:
        dispersion_observation = make_dispersion_observation(
            "fixture:dispersion:%s" % source_native_id,
            document_hit_count=1,
            document_count=1,
            partition_hit_count=1,
            partition_count=1,
            partition_dimension="document",
        ) if mode == "synthetic_fixture" else make_dispersion_observation(
            "production:dispersion-unavailable:%s" % source_native_id
        )
    record: Dict[str, Any] = {
        "schema_version": USAGE_EVIDENCE_SCHEMA,
        "usage_id": "placeholder",
        "source_native_id": source_native_id,
        "language": language,
        "sense_id": sense_id,
        "expression_text": expression_text,
        "context_text": context_text,
        "match_start": match_start,
        "match_end": match_end,
        "usage_branch": usage_branch,
        "register_scope": register_scope,
        "region_scope": region_scope,
        "community_scope": community_scope,
        "time_scope": time_scope,
        "domain_scope": domain_scope,
        "medium_scope": medium_scope,
        "frequency_observation": copy.deepcopy(dict(frequency_observation)),
        "dispersion_observation": copy.deepcopy(dict(dispersion_observation)),
        "source_binding": copy.deepcopy(dict(source_binding)),
        "entity_profile": copy.deepcopy(dict(entity_profile)),
        "expression_adapter": adapt_text(language, expression_text),
        "context_sha256": _sha256(context_text.encode("utf-8")),
        "truth_status": _truth_status(mode),
        "extensions": copy.deepcopy(dict(extensions or {})),
    }
    record["usage_id"] = _usage_identity(record)
    return validate_usage_evidence_record(
        record, mode=mode, source_catalog=source_catalog
    )


def _alignment_identity(value: Mapping[str, Any]) -> str:
    binding = value["source_binding"]
    return _stable_id(
        "concept-alignment-edge",
        binding["source_id"],
        binding["source_revision"],
        value["source_sense_id"],
        value["target_sense_id"],
        value["relationship"],
        value["scope_id"],
        value["support_kind"],
    )


def validate_alignment_edge_record(
    value: Any,
    *,
    mode: str,
    source_catalog: Optional[Mapping[str, Any]] = None,
    path: str = "$",
) -> Dict[str, Any]:
    item = _mapping(value, path)
    fields = (
        "schema_version",
        "alignment_id",
        "source_sense_id",
        "target_sense_id",
        "source_language",
        "target_language",
        "relationship",
        "scope_id",
        "support_kind",
        "source_binding",
        "entity_profile",
        "truth_status",
        "extensions",
    )
    _closed(item, fields, path)
    selected_mode = _enum(mode, EXECUTION_MODES, "$.mode")
    if item["schema_version"] != ALIGNMENT_EDGE_SCHEMA:
        _fail("schema_version", "%s.schema_version" % path, "is unsupported")
    source_language = _language(item["source_language"], "%s.source_language" % path)
    target_language = _language(item["target_language"], "%s.target_language" % path)
    if source_language == target_language:
        _fail("directed_pair", path, "source and target language must differ")
    relationship = _enum(
        item["relationship"], ALIGNMENT_RELATIONSHIPS, "%s.relationship" % path
    )
    support_kind = _enum(
        item["support_kind"], ALIGNMENT_SUPPORT_KINDS, "%s.support_kind" % path
    )
    if support_kind == "counterevidence" and relationship not in {"disputed", "non_equivalent"}:
        _fail("counterevidence", path, "counterevidence requires a disputed/non-equivalent relation")
    if support_kind == "target_realization" and relationship in {"disputed", "non_equivalent"}:
        _fail("counterevidence", path, "disputed/non-equivalent relations cannot support realization")
    binding = validate_source_binding(
        item["source_binding"],
        expected_roles=("lexical_sense", "annotation"),
        language=source_language,
        mode=selected_mode,
        source_catalog=source_catalog,
        path="%s.source_binding" % path,
    )
    normalized = {
        "schema_version": ALIGNMENT_EDGE_SCHEMA,
        "alignment_id": _identifier(item["alignment_id"], "%s.alignment_id" % path),
        "source_sense_id": _identifier(
            item["source_sense_id"], "%s.source_sense_id" % path
        ),
        "target_sense_id": _identifier(
            item["target_sense_id"], "%s.target_sense_id" % path
        ),
        "source_language": source_language,
        "target_language": target_language,
        "relationship": relationship,
        "scope_id": _identifier(item["scope_id"], "%s.scope_id" % path),
        "support_kind": support_kind,
        "source_binding": binding,
        "entity_profile": validate_entity_profile(
            item["entity_profile"], "%s.entity_profile" % path
        ),
        "truth_status": _text(item["truth_status"], "%s.truth_status" % path),
        "extensions": _extensions(item["extensions"], "%s.extensions" % path),
    }
    if normalized["truth_status"] != _truth_status(selected_mode):
        _fail("truth_status", "%s.truth_status" % path, "does not match execution mode")
    expected_id = _alignment_identity(normalized)
    if normalized["alignment_id"] != expected_id:
        _fail("alignment_identity", "%s.alignment_id" % path, "must bind senses, relation, source, and scope")
    return normalized


def make_alignment_edge_record(
    *,
    mode: str,
    source_sense_id: str,
    target_sense_id: str,
    source_language: str,
    target_language: str,
    relationship: str,
    scope_id: str,
    support_kind: str,
    source_binding: Mapping[str, Any],
    entity_profile: Mapping[str, Any],
    extensions: Optional[Mapping[str, Any]] = None,
    source_catalog: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "schema_version": ALIGNMENT_EDGE_SCHEMA,
        "alignment_id": "placeholder",
        "source_sense_id": source_sense_id,
        "target_sense_id": target_sense_id,
        "source_language": source_language,
        "target_language": target_language,
        "relationship": relationship,
        "scope_id": scope_id,
        "support_kind": support_kind,
        "source_binding": copy.deepcopy(dict(source_binding)),
        "entity_profile": copy.deepcopy(dict(entity_profile)),
        "truth_status": _truth_status(mode),
        "extensions": copy.deepcopy(dict(extensions or {})),
    }
    record["alignment_id"] = _alignment_identity(record)
    return validate_alignment_edge_record(
        record, mode=mode, source_catalog=source_catalog
    )


_INDEX_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS index_metadata (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    schema_id TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('production','synthetic_fixture')),
    catalog_sha256 TEXT,
    CHECK ((mode='production' AND catalog_sha256 IS NOT NULL) OR
           (mode='synthetic_fixture' AND catalog_sha256 IS NULL))
);

CREATE TABLE IF NOT EXISTS lexical_senses (
    sense_id TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    part_of_speech TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    independence_key TEXT NOT NULL,
    mode TEXT NOT NULL,
    record_sha256 TEXT NOT NULL UNIQUE,
    record_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_evidence (
    usage_id TEXT PRIMARY KEY,
    sense_id TEXT NOT NULL REFERENCES lexical_senses(sense_id),
    language TEXT NOT NULL,
    usage_branch TEXT NOT NULL,
    register_scope TEXT NOT NULL,
    frequency_status TEXT NOT NULL,
    occurrence_count INTEGER,
    dispersion_status TEXT NOT NULL,
    document_hit_count INTEGER,
    source_id TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    independence_key TEXT NOT NULL,
    mode TEXT NOT NULL,
    record_sha256 TEXT NOT NULL UNIQUE,
    record_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alignment_edges (
    alignment_id TEXT PRIMARY KEY,
    source_sense_id TEXT NOT NULL REFERENCES lexical_senses(sense_id),
    target_sense_id TEXT NOT NULL REFERENCES lexical_senses(sense_id),
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    relationship TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    support_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    independence_key TEXT NOT NULL,
    mode TEXT NOT NULL,
    record_sha256 TEXT NOT NULL UNIQUE,
    record_json TEXT NOT NULL,
    CHECK (source_language <> target_language)
);

CREATE INDEX IF NOT EXISTS lexical_senses_language_idx
    ON lexical_senses(language, sense_id);
CREATE INDEX IF NOT EXISTS lexical_senses_scope_idx
    ON lexical_senses(language, scope_id, part_of_speech, sense_id);
CREATE INDEX IF NOT EXISTS usage_evidence_sense_idx
    ON usage_evidence(sense_id, usage_branch, usage_id);
CREATE INDEX IF NOT EXISTS usage_evidence_language_idx
    ON usage_evidence(language, usage_branch, usage_id);
CREATE INDEX IF NOT EXISTS alignment_edges_source_idx
    ON alignment_edges(source_sense_id, target_language, support_kind, alignment_id);
CREATE INDEX IF NOT EXISTS alignment_edges_target_idx
    ON alignment_edges(target_sense_id, source_language, support_kind, alignment_id);

CREATE TRIGGER IF NOT EXISTS lexical_senses_no_update
BEFORE UPDATE ON lexical_senses BEGIN SELECT RAISE(ABORT, 'lexical_senses immutable'); END;
CREATE TRIGGER IF NOT EXISTS lexical_senses_no_delete
BEFORE DELETE ON lexical_senses BEGIN SELECT RAISE(ABORT, 'lexical_senses immutable'); END;
CREATE TRIGGER IF NOT EXISTS usage_evidence_no_update
BEFORE UPDATE ON usage_evidence BEGIN SELECT RAISE(ABORT, 'usage_evidence immutable'); END;
CREATE TRIGGER IF NOT EXISTS usage_evidence_no_delete
BEFORE DELETE ON usage_evidence BEGIN SELECT RAISE(ABORT, 'usage_evidence immutable'); END;
CREATE TRIGGER IF NOT EXISTS alignment_edges_no_update
BEFORE UPDATE ON alignment_edges BEGIN SELECT RAISE(ABORT, 'alignment_edges immutable'); END;
CREATE TRIGGER IF NOT EXISTS alignment_edges_no_delete
BEFORE DELETE ON alignment_edges BEGIN SELECT RAISE(ABORT, 'alignment_edges immutable'); END;
"""


class OpportunityEvidenceIndex:
    """Bounded local SQLite index for immutable M8 evidence observations."""

    def __init__(
        self,
        path: Union[str, Path],
        *,
        mode: str,
        source_catalog: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.mode = _enum(mode, EXECUTION_MODES, "$.mode")
        self.source_catalog: Optional[Dict[str, Any]]
        if self.mode == "production":
            if source_catalog is None:
                _fail("source_catalog", "$", "production index requires the local catalog")
            self.source_catalog = validate_evidence_source_catalog(source_catalog)
            self.catalog_sha256 = catalog_digest(self.source_catalog)
        else:
            if source_catalog is not None:
                _fail("fixture_boundary", "$", "fixture index must not borrow production catalog authority")
            self.source_catalog = None
            self.catalog_sha256 = None
        self.path = Path(path).expanduser().absolute()
        self._prepare_path()
        self._migrate()

    def _prepare_path(self) -> None:
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if parent.is_symlink() or not parent.is_dir():
            _fail("unsafe_path", "$path", "index parent must be a real directory")
        if self.path.exists() or self.path.is_symlink():
            if self.path.is_symlink() or not self.path.is_file():
                _fail("unsafe_path", "$path", "index must be a regular file")
            details = self.path.stat()
            if details.st_nlink != 1:
                _fail("unsafe_path", "$path", "hard-linked indexes are refused")
            if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
                _fail("unsafe_path", "$path", "index must be owned by the current user")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA temp_store=FILE")
        connection.execute("PRAGMA cache_size=-8192")
        return connection

    def _migrate(self) -> None:
        with self._connect() as connection:
            application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
            user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            objects = int(
                connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
            )
            if objects and application_id != INDEX_APPLICATION_ID:
                _fail("database_identity", "$path", "is not a Hapa M8 evidence index")
            if user_version not in (0, INDEX_SCHEMA_VERSION):
                _fail("database_version", "$path", "has an unsupported schema version")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript(_INDEX_SCHEMA)
            connection.execute("PRAGMA application_id=%d" % INDEX_APPLICATION_ID)
            connection.execute("PRAGMA user_version=%d" % INDEX_SCHEMA_VERSION)
            existing = connection.execute(
                "SELECT schema_id,schema_version,mode,catalog_sha256 FROM index_metadata WHERE singleton=1"
            ).fetchone()
            expected = (
                INDEX_SCHEMA_ID,
                INDEX_SCHEMA_VERSION,
                self.mode,
                self.catalog_sha256,
            )
            if existing is None:
                connection.execute(
                    "INSERT INTO index_metadata(singleton,schema_id,schema_version,mode,catalog_sha256) VALUES(1,?,?,?,?)",
                    expected,
                )
            elif tuple(existing) != expected:
                _fail("database_identity", "$path", "mode or catalog identity changed")
        try:
            self.path.chmod(0o600)
        except OSError as exc:
            raise OpportunityEvidenceError("unsafe_path", "$path", "cannot secure index mode") from exc

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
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
        *,
        table: str,
        id_column: str,
        identifier: str,
        digest: str,
        columns: Sequence[str],
        values: Sequence[Any],
    ) -> str:
        existing = connection.execute(
            "SELECT record_sha256 FROM %s WHERE %s=?" % (table, id_column),
            (identifier,),
        ).fetchone()
        if existing is not None:
            if str(existing[0]) != digest:
                _fail("identity_conflict", "$", "%s reuses an ID with different bytes" % table)
            return "replayed"
        placeholders = ",".join("?" for _ in values)
        connection.execute(
            "INSERT INTO %s(%s) VALUES(%s)" % (table, ",".join(columns), placeholders),
            tuple(values),
        )
        return "inserted"

    def _ingest(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        kind: str,
        max_records: int,
    ) -> Dict[str, Any]:
        limit = _integer(max_records, "$.max_records", minimum=1, maximum=MAX_INGEST_LIMIT)
        counts = {"inserted": 0, "replayed": 0}
        digests: List[str] = []
        with self._transaction() as connection:
            seen = 0
            for seen, raw in enumerate(records, start=1):
                if seen > limit:
                    _fail("ingest_limit", "$", "chunk exceeds %d records" % limit)
                if kind == "lexical_sense":
                    record = validate_lexical_sense_record(
                        raw,
                        mode=self.mode,
                        source_catalog=self.source_catalog,
                        path="$[%d]" % (seen - 1),
                    )
                    digest = _record_digest("hapa.language.lexical-sense-evidence.v1", record)
                    binding = record["source_binding"]
                    outcome = self._insert_exact(
                        connection,
                        table="lexical_senses",
                        id_column="sense_id",
                        identifier=record["sense_id"],
                        digest=digest,
                        columns=(
                            "sense_id", "language", "part_of_speech", "scope_id",
                            "source_id", "source_revision", "independence_key", "mode",
                            "record_sha256", "record_json",
                        ),
                        values=(
                            record["sense_id"], record["language"], record["part_of_speech"],
                            record["scope_id"], binding["source_id"], binding["source_revision"],
                            binding["independence_key"], self.mode, digest,
                            _canonical_json(record).decode("utf-8"),
                        ),
                    )
                elif kind == "usage_evidence":
                    record = validate_usage_evidence_record(
                        raw,
                        mode=self.mode,
                        source_catalog=self.source_catalog,
                        path="$[%d]" % (seen - 1),
                    )
                    sense = connection.execute(
                        "SELECT language FROM lexical_senses WHERE sense_id=?",
                        (record["sense_id"],),
                    ).fetchone()
                    if sense is None or str(sense[0]) != record["language"]:
                        _fail("sense_reference", "$[%d].sense_id" % (seen - 1), "must name an indexed sense in the same language")
                    digest = _record_digest("hapa.language.usage-evidence.v1", record)
                    binding = record["source_binding"]
                    outcome = self._insert_exact(
                        connection,
                        table="usage_evidence",
                        id_column="usage_id",
                        identifier=record["usage_id"],
                        digest=digest,
                        columns=(
                            "usage_id", "sense_id", "language", "usage_branch",
                            "register_scope", "frequency_status", "occurrence_count",
                            "dispersion_status", "document_hit_count",
                            "source_id", "source_revision",
                            "independence_key", "mode", "record_sha256", "record_json",
                        ),
                        values=(
                            record["usage_id"], record["sense_id"], record["language"],
                            record["usage_branch"], record["register_scope"],
                            record["frequency_observation"]["status"],
                            record["frequency_observation"]["occurrence_count"],
                            record["dispersion_observation"]["status"],
                            record["dispersion_observation"]["document_hit_count"],
                            binding["source_id"],
                            binding["source_revision"], binding["independence_key"], self.mode,
                            digest, _canonical_json(record).decode("utf-8"),
                        ),
                    )
                elif kind == "alignment_edge":
                    record = validate_alignment_edge_record(
                        raw,
                        mode=self.mode,
                        source_catalog=self.source_catalog,
                        path="$[%d]" % (seen - 1),
                    )
                    senses = connection.execute(
                        "SELECT sense_id,language FROM lexical_senses WHERE sense_id IN (?,?)",
                        (record["source_sense_id"], record["target_sense_id"]),
                    ).fetchall()
                    language_by_id = {str(row[0]): str(row[1]) for row in senses}
                    if language_by_id.get(record["source_sense_id"]) != record["source_language"]:
                        _fail("sense_reference", "$[%d].source_sense_id" % (seen - 1), "does not resolve to the declared language")
                    if language_by_id.get(record["target_sense_id"]) != record["target_language"]:
                        _fail("sense_reference", "$[%d].target_sense_id" % (seen - 1), "does not resolve to the declared language")
                    digest = _record_digest("hapa.language.concept-alignment-edge.v1", record)
                    binding = record["source_binding"]
                    outcome = self._insert_exact(
                        connection,
                        table="alignment_edges",
                        id_column="alignment_id",
                        identifier=record["alignment_id"],
                        digest=digest,
                        columns=(
                            "alignment_id", "source_sense_id", "target_sense_id",
                            "source_language", "target_language", "relationship", "scope_id",
                            "support_kind", "source_id", "source_revision", "independence_key",
                            "mode", "record_sha256", "record_json",
                        ),
                        values=(
                            record["alignment_id"], record["source_sense_id"],
                            record["target_sense_id"], record["source_language"],
                            record["target_language"], record["relationship"], record["scope_id"],
                            record["support_kind"], binding["source_id"], binding["source_revision"],
                            binding["independence_key"], self.mode, digest,
                            _canonical_json(record).decode("utf-8"),
                        ),
                    )
                else:  # pragma: no cover - private call invariant
                    _fail("kind", "$", "unsupported ingest kind")
                counts[outcome] += 1
                digests.append(digest)
        receipt = {
            "schema_version": "hapa.language.evidence-index-ingest-receipt.v1",
            "mode": self.mode,
            "record_kind": kind,
            "processed": sum(counts.values()),
            "inserted": counts["inserted"],
            "replayed": counts["replayed"],
            "record_sha256s": sorted(digests),
            "network_used": False,
            "truth_status": _truth_status(self.mode),
            "publication_side_effect": False,
        }
        receipt["receipt_sha256"] = _record_digest(
            "hapa.language.evidence-index-ingest-receipt.v1", receipt
        )
        return receipt

    def ingest_lexical_senses(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        max_records: int = DEFAULT_INGEST_LIMIT,
    ) -> Dict[str, Any]:
        return self._ingest(records, kind="lexical_sense", max_records=max_records)

    def ingest_usage_evidence(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        max_records: int = DEFAULT_INGEST_LIMIT,
    ) -> Dict[str, Any]:
        return self._ingest(records, kind="usage_evidence", max_records=max_records)

    def ingest_alignment_edges(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        max_records: int = DEFAULT_INGEST_LIMIT,
    ) -> Dict[str, Any]:
        return self._ingest(records, kind="alignment_edge", max_records=max_records)

    def _one_record(self, table: str, id_column: str, identifier: str) -> Optional[Dict[str, Any]]:
        selected = _identifier(identifier, "$.identifier")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT record_json FROM %s WHERE %s=?" % (table, id_column),
                (selected,),
            ).fetchone()
        return None if row is None else json.loads(str(row[0]))

    def get_sense(self, sense_id: str) -> Optional[Dict[str, Any]]:
        return self._one_record("lexical_senses", "sense_id", sense_id)

    def get_usage(self, usage_id: str) -> Optional[Dict[str, Any]]:
        return self._one_record("usage_evidence", "usage_id", usage_id)

    def get_alignment(self, alignment_id: str) -> Optional[Dict[str, Any]]:
        return self._one_record("alignment_edges", "alignment_id", alignment_id)

    def query_senses(self, language: str, *, limit: int = DEFAULT_QUERY_LIMIT) -> List[Dict[str, Any]]:
        selected_language = _language(language, "$.language")
        selected_limit = _bounded_limit(limit)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT record_json FROM lexical_senses WHERE language=? ORDER BY sense_id LIMIT ?",
                (selected_language, selected_limit),
            ).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    def query_usage(self, sense_id: str, *, limit: int = DEFAULT_QUERY_LIMIT) -> List[Dict[str, Any]]:
        selected = _identifier(sense_id, "$.sense_id")
        selected_limit = _bounded_limit(limit)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT record_json FROM usage_evidence WHERE sense_id=? ORDER BY usage_branch,usage_id LIMIT ?",
                (selected, selected_limit),
            ).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    def query_alignments(
        self,
        source_sense_id: str,
        target_language: str,
        *,
        limit: int = DEFAULT_QUERY_LIMIT,
    ) -> List[Dict[str, Any]]:
        selected_sense = _identifier(source_sense_id, "$.source_sense_id")
        selected_language = _language(target_language, "$.target_language")
        selected_limit = _bounded_limit(limit)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT record_json FROM alignment_edges "
                "WHERE source_sense_id=? AND target_language=? "
                "ORDER BY support_kind,relationship,alignment_id LIMIT ?",
                (selected_sense, selected_language, selected_limit),
            ).fetchall()
        return [json.loads(str(row[0])) for row in rows]

    def build_concept_graph(
        self,
        seed_sense_id: str,
        *,
        max_depth: int = 2,
        max_nodes: int = 100,
        max_edges: int = 200,
    ) -> Dict[str, Any]:
        """Build a deterministic, bounded graph using only explicit edges."""

        seed = _identifier(seed_sense_id, "$.seed_sense_id")
        depth_limit = _integer(max_depth, "$.max_depth", minimum=0, maximum=MAX_GRAPH_DEPTH)
        node_limit = _integer(max_nodes, "$.max_nodes", minimum=1, maximum=MAX_GRAPH_NODES)
        edge_limit = _integer(max_edges, "$.max_edges", minimum=1, maximum=MAX_GRAPH_EDGES)
        seed_record = self.get_sense(seed)
        if seed_record is None:
            _fail("sense_reference", "$.seed_sense_id", "is not indexed")
        nodes: Dict[str, Dict[str, Any]] = {seed: seed_record}
        edges: Dict[str, Dict[str, Any]] = {}
        frontier = [seed]
        truncated = False
        with self._connect() as connection:
            for _depth in range(depth_limit):
                next_frontier: List[str] = []
                for sense_id in sorted(frontier):
                    rows = connection.execute(
                        "SELECT record_json FROM alignment_edges "
                        "WHERE source_sense_id=? OR target_sense_id=? ORDER BY alignment_id LIMIT ?",
                        (sense_id, sense_id, edge_limit + 1),
                    ).fetchall()
                    if len(rows) > edge_limit:
                        truncated = True
                    for row in rows[:edge_limit]:
                        edge = json.loads(str(row[0]))
                        if edge["alignment_id"] not in edges:
                            if len(edges) >= edge_limit:
                                truncated = True
                                break
                            edges[edge["alignment_id"]] = edge
                        for candidate_id in (edge["source_sense_id"], edge["target_sense_id"]):
                            if candidate_id in nodes:
                                continue
                            if len(nodes) >= node_limit:
                                truncated = True
                                continue
                            node = self.get_sense(candidate_id)
                            if node is not None:
                                nodes[candidate_id] = node
                                next_frontier.append(candidate_id)
                frontier = sorted(set(next_frontier))
                if not frontier or len(nodes) >= node_limit or len(edges) >= edge_limit:
                    if frontier and (
                        len(nodes) >= node_limit or len(edges) >= edge_limit
                    ):
                        truncated = True
                    break
        graph = {
            "schema_version": "hapa.language.concept-alignment-graph.v1",
            "mode": self.mode,
            "seed_sense_id": seed,
            "max_depth": depth_limit,
            "max_nodes": node_limit,
            "max_edges": edge_limit,
            "nodes": [nodes[key] for key in sorted(nodes)],
            "edges": [edges[key] for key in sorted(edges)],
            "node_count": len(nodes),
            "edge_count": len(edges),
            "truncated": truncated,
            "graph_semantics": "explicit_source_edges_only_no_ontology_or_truth_inference",
            "truth_status": _truth_status(self.mode),
            "accepted_for_teaching": False,
            "publication_side_effect": False,
        }
        graph["graph_sha256"] = _record_digest(
            "hapa.language.concept-alignment-graph.v1", graph
        )
        return graph

    def integrity_report(self) -> Dict[str, Any]:
        with self._connect() as connection:
            quick_check = str(connection.execute("PRAGMA quick_check").fetchone()[0])
            foreign_keys = [tuple(row) for row in connection.execute("PRAGMA foreign_key_check")]
            counts = {
                table: int(connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])
                for table in ("lexical_senses", "usage_evidence", "alignment_edges")
            }
            rows: List[Tuple[str, str, str]] = []
            for table, identifier in (
                ("lexical_senses", "sense_id"),
                ("usage_evidence", "usage_id"),
                ("alignment_edges", "alignment_id"),
            ):
                rows.extend(
                    (table, str(row[0]), str(row[1]))
                    for row in connection.execute(
                        "SELECT %s,record_sha256 FROM %s ORDER BY %s" % (
                            identifier, table, identifier
                        )
                    )
                )
        content_sha256 = _record_digest(
            "hapa.language.opportunity-evidence-index-content.v1",
            {"mode": self.mode, "catalog_sha256": self.catalog_sha256, "rows": rows},
        )
        report = {
            "schema_version": "hapa.language.opportunity-evidence-integrity.v1",
            "mode": self.mode,
            "catalog_sha256": self.catalog_sha256,
            "quick_check": quick_check,
            "foreign_key_violation_count": len(foreign_keys),
            "counts": counts,
            "content_sha256": content_sha256,
            "ok": quick_check == "ok" and not foreign_keys,
            "network_used": False,
            "truth_status": _truth_status(self.mode),
        }
        report["report_sha256"] = _record_digest(
            "hapa.language.opportunity-evidence-integrity.v1", report
        )
        return report


__all__ = [
    "ALIGNMENT_EDGE_SCHEMA",
    "ALIGNMENT_RELATIONSHIPS",
    "ALIGNMENT_SUPPORT_KINDS",
    "ARTIFACT_FLAGS",
    "CATALOG_EVIDENCE_SCHEMA",
    "ENTITY_KINDS",
    "ENTITY_PROFILE_SCHEMA",
    "EXECUTION_MODES",
    "FREQUENCY_OBSERVATION_SCHEMA",
    "DISPERSION_OBSERVATION_SCHEMA",
    "GENERATOR_FAMILY_IDS",
    "GENERATOR_FAMILY_STATUSES",
    "INDEX_SCHEMA_ID",
    "LEXICAL_SENSE_SCHEMA",
    "MORPHOLOGY_STATUSES",
    "MULTIWORD_STATUSES",
    "NAMESPACE_STATUSES",
    "OpportunityEvidenceError",
    "OpportunityEvidenceIndex",
    "READINESS_SCHEMA",
    "SOURCE_BINDING_SCHEMA",
    "USAGE_BRANCHES",
    "USAGE_EVIDENCE_SCHEMA",
    "build_catalog_completion_evidence",
    "build_production_readiness_report",
    "make_alignment_edge_record",
    "make_entity_profile",
    "make_frequency_observation",
    "make_dispersion_observation",
    "make_fixture_source_binding",
    "make_lexical_sense_record",
    "make_usage_evidence_record",
    "validate_alignment_edge_record",
    "validate_entity_profile",
    "validate_frequency_observation",
    "validate_dispersion_observation",
    "validate_lexical_sense_record",
    "validate_source_binding",
    "validate_usage_evidence_record",
    "unavailable_generator_family_statuses",
]
