"""Closed, non-promoting source catalog for lexical and usage evidence.

The catalog deliberately separates WikiDict's CC0 title-alignment seed from
Wiktionary text, corpus attestations, morphology datasets, pronunciation
material, and private human annotations.  A planned or rights-ambiguous source
is evidence debt; validation never turns availability into authority.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence


CATALOG_SCHEMA_VERSION = "hapa.language.evidence-source-catalog.v1"
CATALOG_TRUTH_STATUS = "source_plan_with_explicit_non_promoting_evidence_debt"
CORE_LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
EVIDENCE_ROLES = (
    "alignment_seed",
    "lexical_sense",
    "monolingual_usage",
    "parallel_context",
    "morphology",
    "pronunciation",
    "annotation",
)
REQUIRED_SOURCE_IDS = (
    "wikidict-legacy-core-six",
    "wiktionary-dumps-core-six",
    "kaikki-wiktextract-core-six",
    "wikipedia-usage-core-six",
    "tatoeba-sentences-core-six",
    "opus-per-corpus-core-six",
    "unimorph-per-language-core-six",
    "commons-pronunciation-core-six",
    "hapa-private-bilingual-annotation",
)
SOURCE_FAMILY_POLICIES: Mapping[str, Mapping[str, Any]] = {
    "wikidict-legacy-core-six": {
        "name": "Pinned legacy WikiDict core-six closure",
        "authority_url": "https://github.com/calderwong/wikidict-it",
        "roles": ("alignment_seed",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "acquired_verified",
        "license_plane": "cc0_wikidict_alignment_seed",
        "selected_for_promotion": False,
        "non_promoting_fallback": "resource_gap",
        "license": {
            "status": "verified_single",
            "expression": "CC0-1.0",
            "authority_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "attribution_required": False,
            "share_alike": False,
            "export_policy": "permitted_with_obligations",
            "local_backup_policy": "eligible_with_obligations",
        },
    },
    "wiktionary-dumps-core-six": {
        "name": "Dated Wikimedia Wiktionary XML dumps",
        "authority_url": "https://dumps.wikimedia.org/",
        "roles": ("lexical_sense", "morphology", "pronunciation"),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "not_acquired",
        "license_plane": "wikimedia_wiktionary_text_sharealike",
        "selected_for_promotion": False,
        "non_promoting_fallback": "evidence_debt",
        "license": {
            "status": "mixed_per_record",
            "expression": "CC-BY-SA-4.0-or-GFDL with imported-text and per-record exceptions",
            "authority_url": "https://dumps.wikimedia.org/legal.html",
            "attribution_required": True,
            "share_alike": True,
            "export_policy": "conditional_per_record",
            "local_backup_policy": "conditional_per_record",
        },
    },
    "kaikki-wiktextract-core-six": {
        "name": "Kaikki Wiktextract derivatives",
        "authority_url": "https://kaikki.org/dictionary/rawdata.html",
        "roles": ("lexical_sense", "morphology", "pronunciation"),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "not_acquired",
        "license_plane": "wikimedia_wiktionary_derived_sharealike",
        "selected_for_promotion": False,
        "non_promoting_fallback": "evidence_debt",
        "license": {
            "status": "mixed_per_record",
            "expression": "upstream Wiktionary CC-BY-SA/GFDL boundaries plus extractor attribution",
            "authority_url": "https://dumps.wikimedia.org/legal.html",
            "attribution_required": True,
            "share_alike": True,
            "export_policy": "conditional_per_record",
            "local_backup_policy": "conditional_per_record",
        },
    },
    "wikipedia-usage-core-six": {
        "name": "Dated Wikimedia Wikipedia text dumps",
        "authority_url": "https://dumps.wikimedia.org/",
        "roles": ("monolingual_usage",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "not_acquired",
        "license_plane": "wikimedia_wikipedia_usage_sharealike",
        "selected_for_promotion": False,
        "non_promoting_fallback": "evidence_debt",
        "license": {
            "status": "mixed_per_record",
            "expression": "CC-BY-SA-4.0-or-GFDL with imported-text and media exceptions",
            "authority_url": "https://dumps.wikimedia.org/legal.html",
            "attribution_required": True,
            "share_alike": True,
            "export_policy": "conditional_per_record",
            "local_backup_policy": "conditional_per_record",
        },
    },
    "tatoeba-sentences-core-six": {
        "name": "Tatoeba sentence and translation-link exports",
        "authority_url": "https://downloads.tatoeba.org/exports/",
        "roles": ("monolingual_usage", "parallel_context"),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "not_acquired",
        "license_plane": "tatoeba_sentence_per_record_attribution",
        "selected_for_promotion": False,
        "non_promoting_fallback": "evidence_debt",
        "license": {
            "status": "mixed_per_record",
            "expression": "default CC-BY-2.0-FR with per-sentence CC0/license and attribution state",
            "authority_url": "https://tatoeba.org/en/terms_of_use",
            "attribution_required": True,
            "share_alike": False,
            "export_policy": "conditional_per_record",
            "local_backup_policy": "conditional_per_record",
        },
    },
    "opus-per-corpus-core-six": {
        "name": "OPUS per-corpus parallel resources",
        "authority_url": "https://opus.nlpl.eu/corpora",
        "roles": ("parallel_context",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "rights_blocked",
        "license_plane": "opus_per_corpus_rights",
        "selected_for_promotion": False,
        "non_promoting_fallback": "resource_gap",
        "license": {
            "status": "mixed_per_member",
            "expression": "per-corpus and upstream-source license; no collection-wide reuse grant",
            "authority_url": "https://opus.nlpl.eu/",
            "attribution_required": True,
            "share_alike": False,
            "export_policy": "conditional_per_member",
            "local_backup_policy": "conditional_per_member",
        },
    },
    "unimorph-per-language-core-six": {
        "name": "UniMorph language datasets",
        "authority_url": "https://unimorph.github.io/",
        "roles": ("morphology",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "rights_blocked",
        "license_plane": "unimorph_per_language_rights",
        "selected_for_promotion": False,
        "non_promoting_fallback": "resource_gap",
        "license": {
            "status": "mixed_per_member",
            "expression": "per-language dataset/source license; blank or unavailable license is unverified",
            "authority_url": "https://unimorph.github.io/",
            "attribution_required": True,
            "share_alike": False,
            "export_policy": "conditional_per_member",
            "local_backup_policy": "conditional_per_member",
        },
    },
    "commons-pronunciation-core-six": {
        "name": "Wikimedia Commons pronunciation media",
        "authority_url": "https://commons.wikimedia.org/",
        "roles": ("pronunciation",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "rights_blocked",
        "license_plane": "commons_audio_per_file_rights",
        "selected_for_promotion": False,
        "non_promoting_fallback": "resource_gap",
        "license": {
            "status": "mixed_per_record",
            "expression": "per-file Wikimedia Commons license and attribution",
            "authority_url": "https://dumps.wikimedia.org/legal.html",
            "attribution_required": True,
            "share_alike": False,
            "export_policy": "conditional_per_record",
            "local_backup_policy": "conditional_per_record",
        },
    },
    "hapa-private-bilingual-annotation": {
        "name": "Hapa local-private bilingual annotation plane",
        "authority_url": "hapa://local-private/bilingual-annotation",
        "roles": ("annotation",),
        "languages": CORE_LANGUAGES,
        "acquisition_status": "not_acquired",
        "license_plane": "local_private_human_annotation",
        "selected_for_promotion": False,
        "non_promoting_fallback": "reviewer_unavailable",
        "license": {
            "status": "verified_single",
            "expression": "consent-scoped local-private annotation",
            "authority_url": "hapa://protocol/local-private-review-authority",
            "attribution_required": True,
            "share_alike": False,
            "export_policy": "local_private_export_never",
            "local_backup_policy": "local_private_encrypted_only",
        },
    },
}
ACQUISITION_STATES = frozenset(
    {"acquired_verified", "not_acquired", "fixture_only", "rights_blocked"}
)
VERSION_STATES = frozenset({"pinned", "unselected", "fixture"})
DIGEST_STATES = frozenset({"verified", "required_before_use", "fixture"})
LICENSE_STATES = frozenset(
    {"verified_single", "mixed_per_record", "mixed_per_member", "unverified"}
)
EXPORT_POLICIES = frozenset(
    {
        "permitted_with_obligations",
        "conditional_per_record",
        "conditional_per_member",
        "local_private_export_never",
        "not_authorized",
    }
)
BACKUP_POLICIES = frozenset(
    {
        "eligible_with_obligations",
        "conditional_per_record",
        "conditional_per_member",
        "local_private_encrypted_only",
        "not_eligible_until_rights_verified",
    }
)
COVERAGE_STATES = frozenset(
    {
        "acquired_seed_only",
        "planned_non_promoting",
        "coverage_unknown",
        "rights_blocked",
        "reviewer_unavailable",
    }
)
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,159}$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class EvidenceCatalogError(ValueError):
    """Stable, path-bearing evidence catalog validation failure."""

    def __init__(self, code: str, path: str, message: str) -> None:
        super().__init__(f"{code} at {path}: {message}")
        self.code = code
        self.path = path


def _fail(code: str, path: str, message: str) -> None:
    raise EvidenceCatalogError(code, path, message)


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail("type", path, "must be an object")
    return value


def _closed(
    value: Mapping[str, Any], required: Sequence[str], path: str
) -> None:
    required_set = set(required)
    missing = sorted(required_set - set(value))
    extras = sorted(set(value) - required_set)
    if missing:
        _fail("required", path, "missing " + ", ".join(missing))
    if extras:
        _fail("unknown_field", path, "unknown " + ", ".join(extras))


def _string(value: Any, path: str, *, nullable: bool = False) -> Optional[str]:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value:
        _fail("string", path, "must be a non-empty string")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise EvidenceCatalogError("utf8", path, "must contain valid Unicode scalar text") from exc
    return value


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail("boolean", path, "must be boolean")
    return value


def _date(value: Any, path: str) -> str:
    selected = _string(value, path)
    assert selected is not None
    if DATE_RE.fullmatch(selected) is None:
        _fail("date", path, "must be an ISO calendar date")
    try:
        year, month, day = (int(part) for part in selected.split("-"))
        import datetime as _datetime

        _datetime.date(year, month, day)
    except ValueError as exc:
        raise EvidenceCatalogError("date", path, "must be an ISO calendar date") from exc
    return selected


def _identifier(value: Any, path: str) -> str:
    selected = _string(value, path)
    assert selected is not None
    if ID_RE.fullmatch(selected) is None:
        _fail("identifier", path, "must be a bounded lowercase identifier")
    return selected


def _enum(value: Any, allowed: frozenset[str], path: str) -> str:
    item = _string(value, path)
    assert item is not None
    if item not in allowed:
        _fail("enum", path, "has an unsupported value")
    return item


def _strings(
    value: Any,
    path: str,
    *,
    allowed: Optional[Sequence[str]] = None,
    allow_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        _fail("array", path, "must be a non-empty array")
    result: list[str] = []
    for index, item in enumerate(value):
        selected = _string(item, f"{path}[{index}]")
        assert selected is not None
        result.append(selected)
    if len(result) != len(set(result)):
        _fail("unique", path, "must not contain duplicates")
    if allowed is not None and not set(result).issubset(set(allowed)):
        _fail("enum", path, "contains an unsupported value")
    return result


def _version(value: Any, path: str, acquisition: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    _closed(item, ("status", "value", "pin_strategy"), path)
    status = _enum(item["status"], VERSION_STATES, f"{path}.status")
    version = _string(item["value"], f"{path}.value", nullable=True)
    strategy = _string(item["pin_strategy"], f"{path}.pin_strategy")
    assert strategy is not None
    if acquisition == "acquired_verified" and (status != "pinned" or version is None):
        _fail("version_pin", path, "verified acquisition requires a pinned version")
    if acquisition in {"not_acquired", "rights_blocked"} and (
        status != "unselected" or version is not None
    ):
        _fail("version_debt", path, "unacquired sources must retain an unselected version")
    if acquisition == "fixture_only" and status != "fixture":
        _fail("version_fixture", path, "fixture-only sources require a fixture version")
    return {"status": status, "value": version, "pin_strategy": strategy}


def _digest_record(value: Any, path: str, acquisition: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    _closed(item, ("status", "algorithm", "value", "strategy"), path)
    status = _enum(item["status"], DIGEST_STATES, f"{path}.status")
    algorithm = _string(item["algorithm"], f"{path}.algorithm")
    digest = _string(item["value"], f"{path}.value", nullable=True)
    strategy = _string(item["strategy"], f"{path}.strategy")
    assert algorithm is not None and strategy is not None
    if algorithm != "sha256":
        _fail("digest_algorithm", f"{path}.algorithm", "must be sha256")
    if acquisition == "acquired_verified":
        if status != "verified" or digest is None or DIGEST_RE.fullmatch(digest) is None:
            _fail("digest_pin", path, "verified acquisition requires a verified SHA-256")
    elif acquisition in {"not_acquired", "rights_blocked"}:
        if status != "required_before_use" or digest is not None:
            _fail("digest_debt", path, "unacquired sources must not fabricate a digest")
    elif acquisition == "fixture_only":
        if status != "fixture" or digest is None or DIGEST_RE.fullmatch(digest) is None:
            _fail("digest_fixture", path, "fixture source requires a fixture SHA-256")
    return {
        "status": status,
        "algorithm": algorithm,
        "value": digest,
        "strategy": strategy,
    }


def _license(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    _closed(
        item,
        (
            "status",
            "expression",
            "authority_url",
            "attribution_required",
            "share_alike",
            "export_policy",
            "local_backup_policy",
            "obligations",
        ),
        path,
    )
    status = _enum(item["status"], LICENSE_STATES, f"{path}.status")
    expression = _string(item["expression"], f"{path}.expression")
    authority_url = _string(item["authority_url"], f"{path}.authority_url")
    attribution = _boolean(item["attribution_required"], f"{path}.attribution_required")
    share_alike = _boolean(item["share_alike"], f"{path}.share_alike")
    export = _enum(item["export_policy"], EXPORT_POLICIES, f"{path}.export_policy")
    backup = _enum(
        item["local_backup_policy"], BACKUP_POLICIES, f"{path}.local_backup_policy"
    )
    obligations = _strings(item["obligations"], f"{path}.obligations")
    if status == "mixed_per_record" and (
        export != "conditional_per_record" or backup != "conditional_per_record"
    ):
        _fail("license_boundary", path, "per-record rights require per-record export and backup gates")
    if status == "mixed_per_member" and (
        export != "conditional_per_member" or backup != "conditional_per_member"
    ):
        _fail("license_boundary", path, "per-member rights require per-member export and backup gates")
    if status == "unverified" and (
        export != "not_authorized" or backup != "not_eligible_until_rights_verified"
    ):
        _fail("license_boundary", path, "unverified rights must fail closed")
    return {
        "status": status,
        "expression": expression,
        "authority_url": authority_url,
        "attribution_required": attribution,
        "share_alike": share_alike,
        "export_policy": export,
        "local_backup_policy": backup,
        "obligations": obligations,
    }


def _source(value: Any, path: str) -> Dict[str, Any]:
    item = _mapping(value, path)
    _closed(
        item,
        (
            "source_id",
            "name",
            "authority_url",
            "roles",
            "languages",
            "acquisition_status",
            "version",
            "digest",
            "license",
            "license_plane",
            "domain_scope",
            "time_scope",
            "retention_scope",
            "selected_for_promotion",
            "non_promoting_fallback",
            "limitations",
        ),
        path,
    )
    source_id = _identifier(item["source_id"], f"{path}.source_id")
    acquisition = _enum(
        item["acquisition_status"], ACQUISITION_STATES, f"{path}.acquisition_status"
    )
    selected = _boolean(item["selected_for_promotion"], f"{path}.selected_for_promotion")
    if acquisition != "acquired_verified" and selected:
        _fail("promotion_boundary", path, "unacquired or blocked evidence cannot promote")
    fallback = _string(item["non_promoting_fallback"], f"{path}.non_promoting_fallback")
    assert fallback is not None
    if fallback not in {"resource_gap", "evidence_debt", "reviewer_unavailable"}:
        _fail("fallback", f"{path}.non_promoting_fallback", "must remain non-promoting")
    result = {
        "source_id": source_id,
        "name": _string(item["name"], f"{path}.name"),
        "authority_url": _string(item["authority_url"], f"{path}.authority_url"),
        "roles": _strings(item["roles"], f"{path}.roles", allowed=EVIDENCE_ROLES),
        "languages": _strings(item["languages"], f"{path}.languages", allowed=CORE_LANGUAGES),
        "acquisition_status": acquisition,
        "version": _version(item["version"], f"{path}.version", acquisition),
        "digest": _digest_record(item["digest"], f"{path}.digest", acquisition),
        "license": _license(item["license"], f"{path}.license"),
        "license_plane": _string(item["license_plane"], f"{path}.license_plane"),
        "domain_scope": _string(item["domain_scope"], f"{path}.domain_scope"),
        "time_scope": _string(item["time_scope"], f"{path}.time_scope"),
        "retention_scope": _string(item["retention_scope"], f"{path}.retention_scope"),
        "selected_for_promotion": selected,
        "non_promoting_fallback": fallback,
        "limitations": _strings(item["limitations"], f"{path}.limitations"),
    }
    license_record = result["license"]
    if license_record["status"] == "unverified" and acquisition != "rights_blocked":
        _fail(
            "license_boundary",
            path,
            "unverified rights require an explicitly rights-blocked source",
        )
    if selected and (
        license_record["status"] != "verified_single"
        or license_record["export_policy"] != "permitted_with_obligations"
        or license_record["local_backup_policy"] != "eligible_with_obligations"
    ):
        _fail(
            "promotion_boundary",
            path,
            "source-level promotion selection requires closed single-source rights",
        )
    if (
        result["license_plane"] == "cc0_wikidict_alignment_seed"
        and source_id != "wikidict-legacy-core-six"
    ):
        _fail(
            "license_boundary",
            f"{path}.license_plane",
            "the WikiDict CC0 plane is reserved to the exact pinned WikiDict source",
        )
    return result


def validate_evidence_source_catalog(value: Any) -> Dict[str, Any]:
    """Validate and deep-copy the closed catalog without resolving any URL."""

    item = _mapping(value, "$")
    _closed(
        item,
        (
            "schema_version",
            "catalog_id",
            "reviewed_on",
            "truth_status",
            "languages",
            "roles",
            "sources",
            "coverage",
            "selection_policy",
            "license_boundaries",
        ),
        "$",
    )
    if item["schema_version"] != CATALOG_SCHEMA_VERSION:
        _fail("schema_version", "$.schema_version", "is unsupported")
    if item["truth_status"] != CATALOG_TRUTH_STATUS:
        _fail("truth_status", "$.truth_status", "must retain the non-promoting boundary")
    languages = _strings(item["languages"], "$.languages", allowed=CORE_LANGUAGES)
    roles = _strings(item["roles"], "$.roles", allowed=EVIDENCE_ROLES)
    if tuple(languages) != CORE_LANGUAGES:
        _fail("language_closure", "$.languages", "must be the ordered core-six closure")
    if tuple(roles) != EVIDENCE_ROLES:
        _fail("role_closure", "$.roles", "must retain every distinct evidence role")
    if not isinstance(item["sources"], list) or not item["sources"]:
        _fail("array", "$.sources", "must be a non-empty array")
    sources = [_source(source, f"$.sources[{index}]") for index, source in enumerate(item["sources"])]
    source_ids = [str(source["source_id"]) for source in sources]
    if len(source_ids) != len(set(source_ids)):
        _fail("unique", "$.sources", "source IDs must be unique")
    if "hapa-private-bilingual-annotation" not in source_ids:
        _fail(
            "privacy_boundary",
            "$.sources",
            "the canonical local-private annotation authority is required",
        )
    if tuple(source_ids) != REQUIRED_SOURCE_IDS:
        _fail(
            "source_family_closure",
            "$.sources",
            "must retain the exact ordered source-family identity closure",
        )
    for index, source in enumerate(sources):
        if source["selected_for_promotion"] and "alignment_seed" in source["roles"]:
            _fail(
                "promotion_boundary",
                f"$.sources[{index}].selected_for_promotion",
                "an alignment seed alone can never become promotion evidence",
            )
        if source["source_id"] == "wikidict-legacy-core-six" and (
            source["roles"] != ["alignment_seed"]
            or source["license_plane"] != "cc0_wikidict_alignment_seed"
            or source["selected_for_promotion"]
        ):
            _fail(
                "promotion_boundary",
                f"$.sources[{index}]",
                "the pinned WikiDict source is a non-promoting alignment seed only",
            )
        if "annotation" in source["roles"]:
            license_record = source["license"]
            if (
                source["roles"] != ["annotation"]
                or source["license_plane"] != "local_private_human_annotation"
                or source["selected_for_promotion"]
                or source["non_promoting_fallback"] != "reviewer_unavailable"
                or license_record["export_policy"] != "local_private_export_never"
                or license_record["local_backup_policy"]
                != "local_private_encrypted_only"
            ):
                _fail(
                    "privacy_boundary",
                    f"$.sources[{index}]",
                    "every annotation source must remain in the canonical export-never private plane",
                )
    coverage = _mapping(item["coverage"], "$.coverage")
    _closed(coverage, CORE_LANGUAGES, "$.coverage")
    normalized_coverage: Dict[str, Dict[str, str]] = {}
    for language in CORE_LANGUAGES:
        row = _mapping(coverage[language], f"$.coverage.{language}")
        _closed(row, EVIDENCE_ROLES, f"$.coverage.{language}")
        normalized_coverage[language] = {
            role: _enum(row[role], COVERAGE_STATES, f"$.coverage.{language}.{role}")
            for role in EVIDENCE_ROLES
        }
        for role in EVIDENCE_ROLES:
            supporting = [
                source
                for source in sources
                if language in source["languages"] and role in source["roles"]
            ]
            if not supporting:
                _fail(
                    "coverage_source",
                    f"$.coverage.{language}.{role}",
                    "has no explicit source or debt record",
                )
            state = normalized_coverage[language][role]
            consistent = {
                "acquired_seed_only": role == "alignment_seed"
                and any(source["acquisition_status"] == "acquired_verified" for source in supporting),
                "planned_non_promoting": any(
                    source["acquisition_status"] == "not_acquired" for source in supporting
                ),
                "coverage_unknown": any(
                    source["acquisition_status"] in {"not_acquired", "rights_blocked"}
                    for source in supporting
                ),
                "rights_blocked": any(
                    source["acquisition_status"] == "rights_blocked" for source in supporting
                ),
                "reviewer_unavailable": any(
                    source["non_promoting_fallback"] == "reviewer_unavailable"
                    for source in supporting
                ),
            }[state]
            if not consistent:
                _fail(
                    "coverage_state",
                    f"$.coverage.{language}.{role}",
                    "does not match the explicit acquisition, rights, or reviewer state",
                )

    for index, source in enumerate(sources):
        family_policy = SOURCE_FAMILY_POLICIES[str(source["source_id"])]
        family_actual = {
            "name": source["name"],
            "authority_url": source["authority_url"],
            "roles": tuple(source["roles"]),
            "languages": tuple(source["languages"]),
            "acquisition_status": source["acquisition_status"],
            "license_plane": source["license_plane"],
            "selected_for_promotion": source["selected_for_promotion"],
            "non_promoting_fallback": source["non_promoting_fallback"],
            "license": {
                field: source["license"][field]
                for field in (
                    "status",
                    "expression",
                    "authority_url",
                    "attribution_required",
                    "share_alike",
                    "export_policy",
                    "local_backup_policy",
                )
            },
        }
        if family_actual != family_policy:
            _fail(
                "license_boundary",
                f"$.sources[{index}]",
                "a required source family cannot change identity, role, rights, or custody policy",
            )

    selection = _mapping(item["selection_policy"], "$.selection_policy")
    _closed(
        selection,
        (
            "network_during_query",
            "pin_before_import",
            "digest_before_import",
            "rights_before_export",
            "missing_evidence_behavior",
            "wikidict_promotion_allowed",
            "promotion_requires_independent_channels",
        ),
        "$.selection_policy",
    )
    if _boolean(selection["network_during_query"], "$.selection_policy.network_during_query"):
        _fail("offline_boundary", "$.selection_policy.network_during_query", "must be false")
    for field in (
        "pin_before_import",
        "digest_before_import",
        "rights_before_export",
        "promotion_requires_independent_channels",
    ):
        if not _boolean(selection[field], f"$.selection_policy.{field}"):
            _fail("selection_boundary", f"$.selection_policy.{field}", "must be true")
    if _boolean(selection["wikidict_promotion_allowed"], "$.selection_policy.wikidict_promotion_allowed"):
        _fail("promotion_boundary", "$.selection_policy.wikidict_promotion_allowed", "must be false")
    if selection["missing_evidence_behavior"] != "typed_evidence_debt_no_promotion":
        _fail("missing_evidence", "$.selection_policy.missing_evidence_behavior", "must fail non-promoting")

    boundaries = _mapping(item["license_boundaries"], "$.license_boundaries")
    _closed(
        boundaries,
        (
            "wikidict_cc0_isolated",
            "wiktionary_share_alike_separate",
            "per_record_attribution_preserved",
            "opus_per_member_gate",
            "private_annotations_export_never",
        ),
        "$.license_boundaries",
    )
    if not all(
        _boolean(boundaries[field], f"$.license_boundaries.{field}")
        for field in boundaries
    ):
        _fail("license_boundary", "$.license_boundaries", "all separation guarantees are mandatory")
    wikidict_planes = {
        source["license_plane"] for source in sources if source["source_id"] == "wikidict-legacy-core-six"
    }
    wiktionary_planes = {
        source["license_plane"] for source in sources if "wiktionary" in str(source["source_id"])
    }
    if not wikidict_planes or wikidict_planes.intersection(wiktionary_planes):
        _fail("license_boundary", "$.sources", "CC0 and Wiktionary planes must remain distinct")

    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_id": _identifier(item["catalog_id"], "$.catalog_id"),
        "reviewed_on": _date(item["reviewed_on"], "$.reviewed_on"),
        "truth_status": CATALOG_TRUTH_STATUS,
        "languages": languages,
        "roles": roles,
        "sources": sources,
        "coverage": normalized_coverage,
        "selection_policy": copy.deepcopy(dict(selection)),
        "license_boundaries": copy.deepcopy(dict(boundaries)),
    }


def catalog_digest(value: Any) -> str:
    """Return the deterministic digest of the validated catalog content."""

    normalized = validate_evidence_source_catalog(value)
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_evidence_source_catalog(path: Path) -> Dict[str, Any]:
    """Load a local regular JSON file; this function never performs network I/O."""

    if path.is_symlink() or not path.is_file():
        _fail("unsafe_path", "$path", "catalog must be a regular local file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCatalogError("invalid_json", "$path", "catalog JSON is invalid") from exc
    return validate_evidence_source_catalog(value)


__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "CATALOG_TRUTH_STATUS",
    "CORE_LANGUAGES",
    "EVIDENCE_ROLES",
    "EvidenceCatalogError",
    "catalog_digest",
    "load_evidence_source_catalog",
    "validate_evidence_source_catalog",
]
