"""Deterministic, source-preserving language adapters for WikiDict titles.

The adapter boundary is intentionally conservative.  WikiDict supplies exact
Wikipedia title text, not lexical analyses.  This module therefore preserves
the exact UTF-8 identity and emits rebuildable search/orthographic projections;
it never infers a lemma, inflection, clitic, morpheme, BCP-47 variety, or script
subtag from a title.

Every derived result records the Python and Unicode-data identity that produced
it.  Exact source identity remains stable across runtimes; derived projection
digests are comparable only when ``adapter_identity_id`` is equal.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
import unicodedata
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


ADAPTER_ALGORITHM_VERSION = "hapa.language.text-adapter.v1"
ADAPTER_IDENTITY_SCHEMA = "hapa.language.text-adapter-identity.v1"
ADAPTER_RESULT_SCHEMA = "hapa.language.text-adapter-result.v1"
REGISTRY_SCHEMA = "hapa.language.text-adapter-registry.v1"
CORE_REGISTRY_VERSION = "hapa.language.text-adapter-registry.core-six.v1"

CORE_LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")

SEGMENTATION_POLICIES = frozenset(
    {
        "orthographic_spans",
        "vietnamese_orthographic_spans",
        "korean_eojeol_spans",
        "whole_text",
    }
)

EXPLICIT_VARIANT_RELATIONS = frozenset(
    {
        "orthographic_variant",
        "script_variant",
        "spacing_variant",
        "transliteration",
        "reading",
        "lemma",
        "inflected_form",
        "clitic_form",
        "compound_variant",
    }
)

_PRIMARY_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}$")
_SCRIPT_RE = re.compile(r"^[A-Za-z]{4}$")
_REGION_RE = re.compile(r"^(?:[A-Za-z]{2}|[0-9]{3})$")
_VARIANT_RE = re.compile(r"^(?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3})$")
_REGISTRY_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_DIAGNOSTIC_BUCKET_ORDER = (
    "han",
    "hiragana",
    "katakana",
    "hangul",
    "latin",
    "mark",
    "common",
    "whitespace",
    "other",
)


class LanguageAdapterError(ValueError):
    """A stable, typed rejection at the language-adapter boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    try:
        encoded = json.dumps(
            dict(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise LanguageAdapterError(
            "canonical_json", "adapter value is not canonical UTF-8 JSON"
        ) from exc
    return encoded


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _digest_record(domain: str, value: Mapping[str, Any]) -> str:
    marker = domain.encode("ascii")
    payload = _canonical_json(value)
    digest = hashlib.sha256()
    digest.update(len(marker).to_bytes(8, "big"))
    digest.update(marker)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)
    return digest.hexdigest()


def _require_text(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise LanguageAdapterError("invalid_text", "%s must be text" % field)
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise LanguageAdapterError(
            "invalid_utf8", "%s must be valid UTF-8 text" % field
        ) from exc
    return value


def _require_token(value: Any, field: str) -> str:
    value = _require_text(value, field)
    if value != value.strip() or any(character.isspace() for character in value):
        raise LanguageAdapterError(
            "invalid_token", "%s must be a non-whitespace token" % field
        )
    return value


def parse_language_tag(value: Any) -> Dict[str, Any]:
    """Parse the deliberately bounded BCP-47 subset used by the registry.

    The parser validates shape, preserves the exact supplied tag, and exposes
    only explicitly declared subtags.  It does not consult likely-subtag data,
    infer a script from text/region, or interpret a region as a variety.
    Extension and private-use subtags are rejected until a versioned registry
    policy explicitly owns them.
    """

    source_tag = _require_token(value, "language_tag")
    if "_" in source_tag:
        raise LanguageAdapterError(
            "invalid_language_tag", "language tags must use hyphen separators"
        )
    parts = source_tag.split("-")
    if not parts or not _PRIMARY_LANGUAGE_RE.fullmatch(parts[0]):
        raise LanguageAdapterError(
            "invalid_language_tag", "language tag has an invalid primary language"
        )

    primary = parts[0].lower()
    index = 1
    script: Optional[str] = None
    region: Optional[str] = None
    variants: List[str] = []

    if index < len(parts) and _SCRIPT_RE.fullmatch(parts[index]):
        script = parts[index].title()
        index += 1
    if index < len(parts) and _REGION_RE.fullmatch(parts[index]):
        region = parts[index].upper()
        index += 1
    while index < len(parts) and _VARIANT_RE.fullmatch(parts[index]):
        variant = parts[index].lower()
        if variant in variants:
            raise LanguageAdapterError(
                "invalid_language_tag", "language tag repeats a variant subtag"
            )
        variants.append(variant)
        index += 1
    if index != len(parts):
        raise LanguageAdapterError(
            "unsupported_language_tag",
            "extensions, extlangs, and private-use subtags need an explicit registry version",
        )

    canonical_parts = [primary]
    if script is not None:
        canonical_parts.append(script)
    if region is not None:
        canonical_parts.append(region)
    canonical_parts.extend(variants)
    return {
        "source_tag": source_tag,
        "canonical_tag": "-".join(canonical_parts),
        "primary_language": primary,
        "declared_script": script,
        "declared_region": region,
        "declared_variants": variants,
        "script_status": (
            "explicit_subtag" if script is not None else "unknown_not_inferred"
        ),
        "variety_status": (
            "explicit_subtags_only"
            if region is not None or variants
            else "unknown_not_inferred"
        ),
    }


@dataclass(frozen=True)
class LanguageSpec:
    """One immutable primary-language adapter registration."""

    language: str
    label: str
    segmentation_policy: str
    allowed_declared_scripts: Tuple[str, ...]

    def __post_init__(self) -> None:
        parsed = parse_language_tag(self.language)
        if parsed["canonical_tag"] != parsed["primary_language"]:
            raise LanguageAdapterError(
                "invalid_language_spec", "language specs register a primary language only"
            )
        if self.language != parsed["primary_language"]:
            raise LanguageAdapterError(
                "invalid_language_spec", "language spec primary tags must be lowercase"
            )
        _require_text(self.label, "label")
        if self.segmentation_policy not in SEGMENTATION_POLICIES:
            raise LanguageAdapterError(
                "invalid_segmentation_policy", "language spec policy is unsupported"
            )
        scripts = tuple(self.allowed_declared_scripts)
        if not scripts or len(scripts) != len(set(scripts)):
            raise LanguageAdapterError(
                "invalid_script_registry", "declared scripts must be non-empty and unique"
            )
        if scripts != tuple(sorted(scripts)):
            raise LanguageAdapterError(
                "invalid_script_registry", "declared scripts must be sorted"
            )
        if any(
            not isinstance(script, str)
            or not _SCRIPT_RE.fullmatch(script)
            or script != script.title()
            for script in scripts
        ):
            raise LanguageAdapterError(
                "invalid_script_registry", "declared scripts must be canonical four-letter subtags"
            )
        object.__setattr__(self, "allowed_declared_scripts", scripts)

    def as_record(self) -> Dict[str, Any]:
        return {
            "language": self.language,
            "label": self.label,
            "segmentation_policy": self.segmentation_policy,
            "allowed_declared_scripts": list(self.allowed_declared_scripts),
            "tag_policy": "explicit_bcp47_subtags_only_no_likely_subtags",
            "lexical_inference": False,
            "script_inference": False,
            "variety_inference": False,
        }


CORE_LANGUAGE_SPECS = (
    LanguageSpec("en", "English", "orthographic_spans", ("Latn",)),
    LanguageSpec("it", "Italian", "orthographic_spans", ("Latn",)),
    LanguageSpec(
        "ja",
        "Japanese",
        "whole_text",
        ("Hani", "Hira", "Jpan", "Kana", "Latn"),
    ),
    LanguageSpec(
        "zh",
        "Chinese",
        "whole_text",
        ("Hani", "Hans", "Hant", "Latn"),
    ),
    LanguageSpec("vi", "Vietnamese", "vietnamese_orthographic_spans", ("Latn",)),
    LanguageSpec(
        "ko",
        "Korean",
        "korean_eojeol_spans",
        ("Hang", "Hani", "Kore", "Latn"),
    ),
)


def _runtime_identity() -> Dict[str, Any]:
    version = "%d.%d.%d" % (
        sys.version_info.major,
        sys.version_info.minor,
        sys.version_info.micro,
    )
    return {
        "python_implementation": platform.python_implementation(),
        "python_version": version,
        "python_cache_tag": getattr(sys.implementation, "cache_tag", None),
        "unicodedata_version": unicodedata.unidata_version,
        "normalization_form": "NFC",
        "case_mapping": "str.casefold",
    }


class LanguageAdapterRegistry:
    """Immutable registry and deterministic adapter dispatcher."""

    def __init__(
        self,
        specs: Sequence[LanguageSpec],
        *,
        registry_version: str,
    ) -> None:
        if (
            not isinstance(registry_version, str)
            or not _REGISTRY_VERSION_RE.fullmatch(registry_version)
        ):
            raise LanguageAdapterError(
                "invalid_registry_version", "registry_version is invalid"
            )
        if not isinstance(specs, Sequence) or not specs:
            raise LanguageAdapterError(
                "invalid_registry", "adapter registry needs at least one language"
            )
        by_language: Dict[str, LanguageSpec] = {}
        for spec in specs:
            if not isinstance(spec, LanguageSpec):
                raise LanguageAdapterError(
                    "invalid_registry", "registry members must be LanguageSpec values"
                )
            if spec.language in by_language:
                raise LanguageAdapterError(
                    "duplicate_language", "adapter registry repeats %s" % spec.language
                )
            by_language[spec.language] = spec
        ordered = tuple(by_language[key] for key in sorted(by_language))
        self._specs = ordered
        self._by_language = MappingProxyType(
            {spec.language: spec for spec in ordered}
        )
        self.registry_version = registry_version

        registry_record = {
            "schema_version": REGISTRY_SCHEMA,
            "registry_version": registry_version,
            "languages": [spec.as_record() for spec in ordered],
        }
        self._registry_digest = _digest_record(
            "hapa.language.text-adapter-registry.v1", registry_record
        )
        identity = {
            "schema_version": ADAPTER_IDENTITY_SCHEMA,
            "algorithm_version": ADAPTER_ALGORITHM_VERSION,
            "registry_version": registry_version,
            "registry_digest": self._registry_digest,
            "runtime": _runtime_identity(),
            "comparison_rule": "derived_digests_comparable_only_with_same_adapter_identity_id",
            "exact_source_identity_runtime_independent": True,
        }
        identity["adapter_identity_id"] = (
            "urn:hapa:language:text-adapter:sha256:"
            + _digest_record("hapa.language.text-adapter-identity.v1", identity)
        )
        self._identity = identity

    @property
    def languages(self) -> Tuple[str, ...]:
        return tuple(spec.language for spec in self._specs)

    @property
    def registry_digest(self) -> str:
        return self._registry_digest

    def identity(self) -> Dict[str, Any]:
        return json.loads(_canonical_json(self._identity).decode("utf-8"))

    def describe(self) -> Dict[str, Any]:
        return {
            "schema_version": REGISTRY_SCHEMA,
            "registry_version": self.registry_version,
            "registry_digest": self.registry_digest,
            "languages": [spec.as_record() for spec in self._specs],
            "adapter_identity": self.identity(),
            "registry_mutability": "immutable_copy_on_expand",
        }

    def with_language(
        self, spec: LanguageSpec, *, registry_version: str
    ) -> "LanguageAdapterRegistry":
        if not isinstance(spec, LanguageSpec):
            raise LanguageAdapterError(
                "invalid_registry", "expansion requires a LanguageSpec"
            )
        if spec.language in self._by_language:
            raise LanguageAdapterError(
                "duplicate_language", "adapter registry already owns %s" % spec.language
            )
        if registry_version == self.registry_version:
            raise LanguageAdapterError(
                "registry_version_reuse",
                "an expanded registry must have a new explicit version",
            )
        return LanguageAdapterRegistry(
            self._specs + (spec,), registry_version=registry_version
        )

    def adapt(
        self,
        language_tag: Any,
        exact_text: Any,
        *,
        explicit_variants: Optional[Iterable[Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        parsed_tag = parse_language_tag(language_tag)
        primary = parsed_tag["primary_language"]
        spec = self._by_language.get(primary)
        if spec is None:
            raise LanguageAdapterError(
                "unregistered_language",
                "language %s requires an explicit registry expansion" % primary,
            )
        declared_script = parsed_tag["declared_script"]
        if (
            declared_script is not None
            and declared_script not in spec.allowed_declared_scripts
        ):
            raise LanguageAdapterError(
                "unregistered_script",
                "script %s is not registered for %s"
                % (declared_script, primary),
            )

        exact_text = _require_text(exact_text, "exact_text")
        exact_utf8 = exact_text.encode("utf-8")
        nfc_text = unicodedata.normalize("NFC", exact_text)
        nfc_casefold = unicodedata.normalize("NFC", nfc_text.casefold())
        segments = _segments(exact_text, spec.segmentation_policy)
        variants = _explicit_variants(explicit_variants)
        diagnostics = _unicode_diagnostics(exact_text)

        result: Dict[str, Any] = {
            "schema_version": ADAPTER_RESULT_SCHEMA,
            "adapter_identity": self.identity(),
            "language": parsed_tag,
            "language_registration": spec.as_record(),
            "source": {
                "exact_text": exact_text,
                "exact_utf8_sha256": _sha256(exact_utf8),
                "exact_utf8_bytes": len(exact_utf8),
                "identity_policy": "exact_utf8_no_trim_no_normalization_no_entity_transform",
                "runtime_independent_identity": True,
            },
            "derived_search": {
                "nfc_text": nfc_text,
                "nfc_utf8_sha256": _sha256(nfc_text.encode("utf-8")),
                "nfc_casefold_text": nfc_casefold,
                "nfc_casefold_utf8_sha256": _sha256(
                    nfc_casefold.encode("utf-8")
                ),
                "nfc_changed_source": nfc_text != exact_text,
                "casefold_changed_nfc": nfc_casefold != nfc_text,
                "source_preserved": True,
                "lossy": True,
                "reversible": False,
                "comparison_scope": "same_adapter_identity_only",
                "transliteration_generated": False,
            },
            "segmentation": {
                "policy": spec.segmentation_policy,
                "segments": segments,
                "round_trip_exact": "".join(
                    segment["text"] for segment in segments
                )
                == exact_text,
                "word_count_available": False,
                "universal_whitespace_token_rule_allowed": False,
                "lemma_inferred": False,
                "inflection_inferred": False,
                "clitic_inferred": False,
                "morpheme_inferred": False,
            },
            "unicode_diagnostics": diagnostics,
            "explicit_variants": variants,
            "variant_policy": {
                "generated_variants": False,
                "caller_supplied_evidence_required": True,
                "variety_inferred": False,
                "script_tag_inferred": False,
            },
            "truth_boundary": {
                "wikidict_title_only": True,
                "lexical_analysis_claimed": False,
                "translation_equivalence_claimed": False,
                "lexical_absence_claimed": False,
                "teaching_acceptance_side_effect": False,
            },
        }
        digest_basis = dict(result)
        result["projection_digest"] = _digest_record(
            "hapa.language.text-adapter-result.v1", digest_basis
        )
        return result


def _explicit_variants(
    values: Optional[Iterable[Mapping[str, Any]]]
) -> List[Dict[str, Any]]:
    if values is None:
        return []
    if isinstance(values, (str, bytes, Mapping)):
        raise LanguageAdapterError(
            "invalid_variants", "explicit_variants must be an iterable of records"
        )
    result: List[Dict[str, Any]] = []
    seen = set()
    for index, raw in enumerate(values):
        if not isinstance(raw, Mapping):
            raise LanguageAdapterError(
                "invalid_variant", "explicit variant %d must be a record" % index
            )
        fields = {"text", "relation", "evidence_id"}
        if set(raw) != fields:
            raise LanguageAdapterError(
                "invalid_variant",
                "explicit variant %d must have exactly text, relation, evidence_id"
                % index,
            )
        text = _require_text(raw["text"], "explicit_variants[%d].text" % index)
        relation = _require_token(
            raw["relation"], "explicit_variants[%d].relation" % index
        )
        if relation not in EXPLICIT_VARIANT_RELATIONS:
            raise LanguageAdapterError(
                "invalid_variant_relation",
                "explicit variant %d has an unsupported relation" % index,
            )
        evidence_id = _require_token(
            raw["evidence_id"], "explicit_variants[%d].evidence_id" % index
        )
        identity = (text, relation, evidence_id)
        if identity in seen:
            raise LanguageAdapterError(
                "duplicate_variant", "explicit variant evidence is duplicated"
            )
        seen.add(identity)
        nfc = unicodedata.normalize("NFC", text)
        result.append(
            {
                "ordinal": index,
                "text": text,
                "exact_utf8_sha256": _sha256(text.encode("utf-8")),
                "relation": relation,
                "evidence_id": evidence_id,
                "nfc_text": nfc,
                "nfc_casefold_text": unicodedata.normalize("NFC", nfc.casefold()),
                "authority": "caller_supplied_explicit_evidence",
                "inferred": False,
            }
        )
    return result


def _segment_record(
    exact_text: str,
    index: int,
    start: int,
    end: int,
    kind: str,
    interpretation: str,
) -> Dict[str, Any]:
    prefix = exact_text[:start].encode("utf-8")
    body = exact_text[start:end].encode("utf-8")
    return {
        "index": index,
        "start_codepoint": start,
        "end_codepoint": end,
        "start_utf8_byte": len(prefix),
        "end_utf8_byte": len(prefix) + len(body),
        "text": exact_text[start:end],
        "kind": kind,
        "interpretation": interpretation,
    }


def _spans(exact_text: str) -> List[Tuple[int, int, bool]]:
    result: List[Tuple[int, int, bool]] = []
    start = 0
    whitespace = exact_text[0].isspace()
    for index in range(1, len(exact_text)):
        current = exact_text[index].isspace()
        if current != whitespace:
            result.append((start, index, whitespace))
            start = index
            whitespace = current
    result.append((start, len(exact_text), whitespace))
    return result


def _segments(exact_text: str, policy: str) -> List[Dict[str, Any]]:
    if policy == "whole_text":
        return [
            _segment_record(
                exact_text,
                0,
                0,
                len(exact_text),
                "whole_text",
                "no_tokenization_script_diagnostics_only",
            )
        ]

    result: List[Dict[str, Any]] = []
    for index, (start, end, whitespace) in enumerate(_spans(exact_text)):
        if whitespace:
            kind = "orthographic_whitespace"
            interpretation = "exact_separator_not_a_universal_word_boundary"
        elif policy == "korean_eojeol_spans":
            kind = "eojeol_orthographic_span"
            interpretation = "spacing_unit_not_morpheme_analysis"
        elif policy == "vietnamese_orthographic_spans":
            kind = "vietnamese_orthographic_span"
            interpretation = "space_separated_orthographic_unit_not_word_analysis"
        else:
            kind = "orthographic_nonspace_span"
            interpretation = "surface_span_not_lemma_inflection_clitic_or_compound_analysis"
        result.append(
            _segment_record(
                exact_text, index, start, end, kind, interpretation
            )
        )
    return result


def _in_ranges(value: int, ranges: Sequence[Tuple[int, int]]) -> bool:
    return any(start <= value <= end for start, end in ranges)


_HAN_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2FA1F),
    (0x30000, 0x323AF),
)
_HIRAGANA_RANGES = ((0x3040, 0x309F), (0x1B001, 0x1B11F), (0x1B150, 0x1B152))
_KATAKANA_RANGES = (
    (0x30A0, 0x30FF),
    (0x31F0, 0x31FF),
    (0xFF65, 0xFF9F),
    (0x1B000, 0x1B000),
    (0x1B120, 0x1B167),
)
_HANGUL_RANGES = (
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
    (0xA960, 0xA97F),
    (0xAC00, 0xD7A3),
    (0xD7B0, 0xD7FF),
)


def _diagnostic_bucket(character: str) -> str:
    point = ord(character)
    if character.isspace():
        return "whitespace"
    if _in_ranges(point, _HAN_RANGES):
        return "han"
    if _in_ranges(point, _HIRAGANA_RANGES):
        return "hiragana"
    if _in_ranges(point, _KATAKANA_RANGES):
        return "katakana"
    if _in_ranges(point, _HANGUL_RANGES):
        return "hangul"
    category = unicodedata.category(character)
    if category.startswith("M"):
        return "mark"
    if "LATIN" in unicodedata.name(character, ""):
        return "latin"
    if category[0] in {"N", "P", "S"} or category == "Cf":
        return "common"
    return "other"


def _unicode_diagnostics(exact_text: str) -> Dict[str, Any]:
    counts = {bucket: 0 for bucket in _DIAGNOSTIC_BUCKET_ORDER}
    categories: Dict[str, int] = {}
    format_counts: Dict[str, int] = {}
    for character in exact_text:
        counts[_diagnostic_bucket(character)] += 1
        category = unicodedata.category(character)
        categories[category] = categories.get(category, 0) + 1
        if category == "Cf":
            codepoint = "U+%04X" % ord(character)
            format_counts[codepoint] = format_counts.get(codepoint, 0) + 1
    return {
        "method": "bounded_codepoint_bucket_diagnostic_v1_not_unicode_script_property",
        "unicode_data_version": unicodedata.unidata_version,
        "bucket_counts": {
            bucket: counts[bucket]
            for bucket in _DIAGNOSTIC_BUCKET_ORDER
            if counts[bucket]
        },
        "general_category_counts": {
            key: categories[key] for key in sorted(categories)
        },
        "format_codepoint_counts": {
            key: format_counts[key] for key in sorted(format_counts)
        },
        "declared_script_validated_from_text": False,
        "script_tag_inferred": False,
        "variety_inferred": False,
    }


CORE_REGISTRY = LanguageAdapterRegistry(
    CORE_LANGUAGE_SPECS, registry_version=CORE_REGISTRY_VERSION
)


def adapt_text(
    language_tag: Any,
    exact_text: Any,
    *,
    explicit_variants: Optional[Iterable[Mapping[str, Any]]] = None,
    registry: LanguageAdapterRegistry = CORE_REGISTRY,
) -> Dict[str, Any]:
    """Adapt one exact title through an explicit immutable registry."""

    if not isinstance(registry, LanguageAdapterRegistry):
        raise LanguageAdapterError(
            "invalid_registry", "registry must be a LanguageAdapterRegistry"
        )
    return registry.adapt(
        language_tag, exact_text, explicit_variants=explicit_variants
    )


__all__ = [
    "ADAPTER_ALGORITHM_VERSION",
    "ADAPTER_IDENTITY_SCHEMA",
    "ADAPTER_RESULT_SCHEMA",
    "CORE_LANGUAGES",
    "CORE_LANGUAGE_SPECS",
    "CORE_REGISTRY",
    "CORE_REGISTRY_VERSION",
    "EXPLICIT_VARIANT_RELATIONS",
    "LanguageAdapterError",
    "LanguageAdapterRegistry",
    "LanguageSpec",
    "adapt_text",
    "parse_language_tag",
]
