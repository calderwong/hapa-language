"""Deterministic, non-acquiring source locks for independent evidence.

The committed manifests close source selection, transport metadata, rights,
capacity policy, and typed debt.  They never fetch production corpus bytes,
manufacture a publisher checksum, approve a Mandarin product scope, or turn a
fixture-accepted extractor into production evidence. Runtime drift evaluation
is pure and read-only.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .constants import asset_root
from .events import canonical_json
from .wiktextract_toolchain import (
    WiktextractToolchainError,
    verify_wiktextract_artifact_inventory,
)


SOURCE_LOCK_SCHEMA = "hapa.language.source-lock.v1"
TOOLCHAIN_LOCK_SCHEMA = "hapa.language.wiktextract-toolchain-lock.v2"
STATUS_SCHEMA = "hapa.language.source-lock-status.v3"
CORE_LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
TATOEBA_LANGUAGE_CODES = {
    "en": "eng",
    "it": "ita",
    "ja": "jpn",
    "zh": "cmn",
    "vi": "vie",
    "ko": "kor",
}
CAPACITY_FIELDS = (
    "volume_total_bytes",
    "immediately_free_bytes",
    "important_usage_available_bytes",
    "estimated_reclaimable_bytes",
    "build_peak_bytes",
    "untouched_reserve_bytes",
    "measured_at",
    "expires_at",
)
MANIFEST_FILENAMES = {
    "wiktionary": "wiktionary-core-six-20260701.json",
    "tatoeba": "tatoeba-core-six-weekly-20260711.json",
    "wiktextract": "wiktextract-toolchain-lock.json",
}
EXPECTED_MANIFEST_DIGESTS = {
    "source-lock:wiktionary:core-six:20260701": (
        "a8d0ecaf424ab7ea2485aa4b8f759e53820c652920d3a830b9d45fb5d539320d"
    ),
    "source-lock:tatoeba:core-six:weekly-20260711": (
        "003163484e70a77af10b1a3cb0cca0f60352e3cf31f880a8f09d8a5fea15ae16"
    ),
    "toolchain-lock:wiktextract:core-six:e62056b1": (
        "ceb3290922e41bb0910155bd2b2697395a295255ae7fd3e342037ced2d31e22f"
    ),
}
WIKTIONARY_MEMBERS = (
    ("en", "enwiktionary", 1609343112, "f56738128294cfba71d6919899df00b328f3a3d8"),
    ("it", "itwiktionary", 70997844, "2bdd444236f7dcd26fee3652dbd641c31d0d9651"),
    ("ja", "jawiktionary", 91625578, "a988779d16515d20f9a1e0d322483f744e15cbb8"),
    ("zh", "zhwiktionary", 280761920, "2c866dafae0a95da3850d8e269f0366d1338d418"),
    ("vi", "viwiktionary", 61628424, "266f2e3a1f2fea2ce20dd099bf31626990560b07"),
    ("ko", "kowiktionary", 47320816, "76c74a2ef8c37847116b61d8754a23f0a95bf591"),
)
WIKTEXTRACT_COMMITS = {
    "wiktextract": "e62056b1f7954ce7b17730606bfa7707b63af3cd",
    "wikitextprocessor": "e7887d54f58ea8a33318dbecb8317bba5e62b933",
    "mediawiki-extensions-Scribunto": "d35ca1f8d5fd23f1a9915e497cc00cac238f28c4",
}
SHA1 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
STRONG_ETAG = re.compile(r'^"[0-9a-f]+-[0-9a-f]+"$')


class SourceLockError(ValueError):
    """Stable failure from a closed source-lock contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise SourceLockError(code, message)


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        _fail(code, message)


def _closed(value: Any, fields: Sequence[str], code: str) -> Mapping[str, Any]:
    _require(isinstance(value, Mapping), code, "source-lock object is invalid")
    _require(set(value) == set(fields), code, "source-lock fields are not closed")
    return value


def _parse_instant(value: Any, code: str) -> datetime:
    _require(isinstance(value, str) and value.endswith("Z"), code, "instant is invalid")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise SourceLockError(code, "instant is invalid") from exc
    _require(parsed.utcoffset() is not None, code, "instant is not timezone aware")
    return parsed.astimezone(timezone.utc)


def manifest_digest(value: Mapping[str, Any]) -> str:
    """Hash the canonical manifest basis without its self-describing digest."""

    basis = copy.deepcopy(dict(value))
    basis.pop("manifest_sha256", None)
    return hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest()


def _validate_manifest_digest(value: Mapping[str, Any]) -> None:
    lock_id = value.get("lock_id")
    supplied = value.get("manifest_sha256")
    _require(
        isinstance(lock_id, str) and lock_id in EXPECTED_MANIFEST_DIGESTS,
        "source_lock_identity",
        "source-lock identity is not recognized",
    )
    _require(
        isinstance(supplied, str) and SHA256.fullmatch(supplied) is not None,
        "source_lock_digest",
        "source-lock digest is invalid",
    )
    _require(
        supplied == manifest_digest(value) == EXPECTED_MANIFEST_DIGESTS[lock_id],
        "source_lock_digest",
        "source-lock digest does not match the committed lock",
    )


def _validate_capacity(value: Any, expected_compressed: int) -> None:
    capacity = _closed(
        value,
        (
            "protocol",
            "receipt_max_age_seconds",
            "required_live_fields",
            "planning_caps_not_measurements",
            "caps_bytes",
            "start_gate",
            "independent_backup_required",
        ),
        "source_lock_capacity",
    )
    _require(
        capacity["protocol"] == "hapa.language.macos-capacity-receipt.v2"
        and capacity["receipt_max_age_seconds"] == 300
        and tuple(capacity["required_live_fields"]) == CAPACITY_FIELDS
        and capacity["planning_caps_not_measurements"] is True
        and capacity["independent_backup_required"] is True,
        "source_lock_capacity",
        "capacity policy is invalid",
    )
    caps = _closed(
        capacity["caps_bytes"],
        (
            "compressed_source",
            "extraction_output",
            "normalized_index",
            "rebuild_workspace",
            "quarantine",
            "build_peak",
            "backup_destination_minimum",
            "untouched_reserve",
        ),
        "source_lock_capacity",
    )
    _require(
        caps["compressed_source"] == expected_compressed
        and all(isinstance(item, int) and not isinstance(item, bool) and item > 0 for item in caps.values())
        and caps["build_peak"] >= caps["compressed_source"]
        and caps["backup_destination_minimum"] >= caps["compressed_source"]
        and caps["untouched_reserve"] == 68719476736,
        "source_lock_capacity",
        "capacity caps are invalid",
    )


def _validate_acquisition_false(value: Any, *, tatoeba: bool = False) -> None:
    fields = [
        "source_bytes_acquired",
        "local_sha256",
        "queryable",
        "promotion_allowed",
    ]
    if tatoeba:
        fields.extend(
            [
                "human_checksum_authority_recorded",
                "human_mandarin_scope_authority_recorded",
            ]
        )
    fields.append("next_gate")
    acquisition = _closed(value, fields, "source_lock_acquisition")
    _require(
        acquisition["source_bytes_acquired"] is False
        and acquisition["local_sha256"] is None
        and acquisition["queryable"] is False
        and acquisition["promotion_allowed"] is False,
        "source_lock_acquisition",
        "committed source lock may not claim acquired bytes",
    )
    if tatoeba:
        _require(
            acquisition["human_checksum_authority_recorded"] is False
            and acquisition["human_mandarin_scope_authority_recorded"] is False,
            "source_lock_human_authority",
            "source lock may not fabricate Human authority",
        )


def validate_wiktionary_source_lock(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate six edition relations and their exact 18-member custody lock."""

    top = _closed(
        value,
        (
            "schema_version",
            "lock_id",
            "source_family",
            "truth_status",
            "selected_at",
            "cohort",
            "authority",
            "languages",
            "publisher_digest",
            "rights",
            "capacity",
            "custody",
            "members",
            "expected_xml_total_bytes",
            "expected_total_bytes",
            "extraction_dependency_recommendation",
            "debts",
            "acquisition",
            "manifest_sha256",
        ),
        "source_lock_fields",
    )
    _require(
        top["schema_version"] == SOURCE_LOCK_SCHEMA
        and top["lock_id"] == "source-lock:wiktionary:core-six:20260701"
        and top["source_family"] == "wikimedia_wiktionary_xml"
        and top["truth_status"] == "metadata_locked_no_source_bytes_acquired",
        "source_lock_identity",
        "Wiktionary lock identity is invalid",
    )
    _parse_instant(top["selected_at"], "source_lock_time")
    cohort = _closed(
        top["cohort"],
        ("kind", "value", "mutable", "expires_at", "drift_policy"),
        "source_lock_cohort",
    )
    _require(
        cohort["kind"] == "immutable_dated_dump"
        and cohort["value"] == "20260701"
        and cohort["mutable"] is False
        and cohort["expires_at"] is None,
        "source_lock_cohort",
        "Wiktionary cohort is not the exact dated lock",
    )
    _require(
        isinstance(top["languages"], list)
        and [row.get("hapa_language") for row in top["languages"]] == list(CORE_LANGUAGES)
        and [row.get("source_edition") for row in top["languages"]]
        == [row[1] for row in WIKTIONARY_MEMBERS]
        and all(
            row.get("scope") == "edition_corpus_not_entry_language"
            and row.get("coverage_claim") == "unmeasured"
            for row in top["languages"]
        ),
        "source_lock_language_scope",
        "Wiktionary language scope is invalid",
    )
    publisher = _closed(
        top["publisher_digest"],
        ("status", "algorithm", "cryptographic_role"),
        "source_lock_publisher_digest",
    )
    _require(
        publisher["status"] == "published_per_edition"
        and publisher["algorithm"] == "sha1",
        "source_lock_publisher_digest",
        "Wiktionary publisher digest policy is invalid",
    )
    members = top["members"]
    _require(
        isinstance(members, list) and len(members) == 6,
        "source_lock_members",
        "Wiktionary lock must contain six edition relations",
    )
    custody = _closed(
        top["custody"],
        (
            "artifact_member_count",
            "relation_count",
            "role_counts",
            "metadata_total_bytes",
            "xml_total_bytes",
            "cohort_total_bytes",
            "publication_policy",
            "offline_revalidation_required",
            "metadata_transport",
            "xml_transport",
            "inventory_schema",
        ),
        "source_lock_custody",
    )
    role_counts = _closed(
        custody["role_counts"],
        ("dumpstatus_json", "publisher_sha1_manifest", "pages_articles_xml_bz2"),
        "source_lock_custody",
    )
    _require(
        custody["artifact_member_count"] == 18
        and custody["relation_count"] == 6
        and dict(role_counts)
        == {
            "dumpstatus_json": 6,
            "publisher_sha1_manifest": 6,
            "pages_articles_xml_bz2": 6,
        }
        and custody["metadata_total_bytes"] == 169059
        and custody["xml_total_bytes"] == 2161677694
        and custody["cohort_total_bytes"] == 2161846753
        and custody["publication_policy"]
        == "atomic_18_of_18_plus_6_offline_relation_proofs"
        and custody["offline_revalidation_required"] is True
        and custody["metadata_transport"]
        == "bounded_exact_get_no_redirect_no_resume_identity_encoding"
        and custody["xml_transport"]
        == "bounded_exact_get_range_resume_bound_to_etag_and_last_modified_via_if_range"
        and custody["inventory_schema"]
        == "hapa.language.wiktionary-acquisition-inventory.v2",
        "source_lock_custody",
        "Wiktionary 18-member custody policy is invalid",
    )
    observed = []
    metadata_observed = []
    member_fields = (
        "member_id",
        "role",
        "hapa_language",
        "source_edition",
        "filename",
        "url",
        "expected_bytes",
        "publisher_sha1",
        "dumpstatus_url",
        "dumpstatus_job",
        "dumpstatus_expected",
        "dumpstatus_expected_bytes",
        "dumpstatus_sha256",
        "publisher_digest_url",
        "publisher_digest_expected_bytes",
        "publisher_digest_sha256",
    )
    for member in members:
        row = _closed(member, member_fields, "source_lock_member")
        language = row["hapa_language"]
        edition = row["source_edition"]
        filename = "%s-20260701-pages-articles.xml.bz2" % edition
        base = "https://dumps.wikimedia.org/%s/20260701" % edition
        expected_job = (
            "articlesdumprecombine" if language in {"en", "zh"} else "articlesdump"
        )
        _require(
            row["member_id"] == "wiktionary:%s:20260701:pages-articles" % language
            and row["role"] == "pages_articles_xml_bz2"
            and row["filename"] == filename
            and row["url"] == "%s/%s" % (base, filename)
            and "/latest/" not in row["url"]
            and row["dumpstatus_url"] == "%s/dumpstatus.json" % base
            and row["dumpstatus_job"] == expected_job
            and row["dumpstatus_expected"] == "done"
            and row["publisher_digest_url"] == "%s/%s-20260701-sha1sums.txt" % (base, edition)
            and isinstance(row["expected_bytes"], int)
            and SHA1.fullmatch(row["publisher_sha1"]) is not None,
            "source_lock_member",
            "Wiktionary member metadata is invalid",
        )
        observed.append((language, edition, row["expected_bytes"], row["publisher_sha1"]))
        _require(
            isinstance(row["dumpstatus_expected_bytes"], int)
            and row["dumpstatus_expected_bytes"] > 0
            and SHA256.fullmatch(row["dumpstatus_sha256"]) is not None
            and isinstance(row["publisher_digest_expected_bytes"], int)
            and row["publisher_digest_expected_bytes"] > 0
            and SHA256.fullmatch(row["publisher_digest_sha256"]) is not None,
            "source_lock_member",
            "Wiktionary raw publisher metadata pins are invalid",
        )
        metadata_observed.append(
            (
                row["dumpstatus_expected_bytes"],
                row["dumpstatus_sha256"],
                row["publisher_digest_expected_bytes"],
                row["publisher_digest_sha256"],
            )
        )
    _require(tuple(observed) == WIKTIONARY_MEMBERS, "source_lock_member", "Wiktionary member selection drifted")
    _require(
        top["expected_xml_total_bytes"] == 2161677694
        and top["expected_total_bytes"] == 2161846753
        and sum(row["expected_bytes"] for row in members)
        == top["expected_xml_total_bytes"],
        "source_lock_total",
        "Wiktionary byte total is invalid",
    )
    _require(
        tuple(metadata_observed)
        == (
            (59271, "a1972369d00791a72d115952f8ad44624bcd65d288952e33058918030518c4ee", 20972, "d1a84803e79a73ff665d46da5a08bee02d7f0248281eaa15bead684f7e85bf11"),
            (11921, "9d3794994c66e84e1a6a8e52b23174c197a604cf4f4f352ac9465fcde73ff6da", 3238, "dfec876c5813950114a9b83b6b2c5a4bfd7d7ce08b44a65c69a5cc453e9da2c9"),
            (11927, "b877b4feae8947637f562e13225950c402989f0099685f48d0ac74cbcc885642", 3238, "f529f3777019e3bdbd821beb4c1c08cf272e92d3e66af4e2bed243617a63bc49"),
            (21501, "611d3ebae1d7bba6e8ec59178e6be599783de02e88953669e43258fc4db7271a", 6672, "b721273e29e5f2c2aea968a0e0d94200efd98e628c4ae52c8676d1aa532767d6"),
            (11924, "7efdac792149fc5e4d165cd7e0fc62f439270ac48611ee8b3577d4a2f8791bd1", 3238, "f78651ada7a2b6fe6ad1bccd3b1ac65d669c5f33cbae8e9dc53526a2d0cdaca2"),
            (11919, "9a936c1afbc59c5bd4e0abdd219e0047dced9fd3c1eb4f431a98562bfd77e21f", 3238, "2d9e50b2c53aa7f5656af8375412c4c385caff4a504fc31e6a611da14a12865b"),
        )
        and sum(item[0] + item[2] for item in metadata_observed)
        == custody["metadata_total_bytes"]
        and top["expected_xml_total_bytes"] + custody["metadata_total_bytes"]
        == top["expected_total_bytes"]
        == custody["cohort_total_bytes"],
        "source_lock_member",
        "Wiktionary raw metadata member selection drifted",
    )
    extraction = _closed(
        top["extraction_dependency_recommendation"],
        (
            "status",
            "source_role",
            "snapshot_date",
            "dumpstatus_job",
            "dumpstatus_expected",
            "member_count",
            "expected_total_bytes",
            "included_in_source_custody_cohort",
            "acquisition_allowed_by_this_lock",
            "semantic_scope",
            "semantic_scope_excludes",
            "members",
            "next_gate",
        ),
        "source_lock_extraction_dependency",
    )
    siteinfo = extraction["members"]
    _require(
        extraction["status"] == "recommended_separate_source_lock_required"
        and extraction["source_role"] == "dated_siteinfo2_namespace_metadata"
        and extraction["snapshot_date"] == "20260701"
        and extraction["dumpstatus_job"] == "namespacesv2"
        and extraction["dumpstatus_expected"] == "done"
        and extraction["member_count"] == 6
        and extraction["expected_total_bytes"] == 43052
        and extraction["included_in_source_custody_cohort"] is False
        and extraction["acquisition_allowed_by_this_lock"] is False
        and extraction["semantic_scope"]
        == ["namespaces", "namespace_aliases", "magicwords", "general"]
        and extraction["semantic_scope_excludes"] == ["interwiki"]
        and isinstance(siteinfo, list)
        and len(siteinfo) == 6
        and sum(row.get("expected_bytes", 0) for row in siteinfo) == 43052
        and [row.get("hapa_language") for row in siteinfo] == list(CORE_LANGUAGES)
        and all(
            set(row) == {"hapa_language", "filename", "expected_bytes", "publisher_sha1"}
            and row["filename"]
            == "%swiktionary-20260701-siteinfo2-namespacesv2.json.gz"
            % row["hapa_language"]
            and isinstance(row["expected_bytes"], int)
            and SHA1.fullmatch(row["publisher_sha1"]) is not None
            for row in siteinfo
        ),
        "source_lock_extraction_dependency",
        "siteinfo2 must remain a separate exact extraction-dependency recommendation",
    )
    rights = top["rights"]
    _require(
        rights.get("license_plane") == "wikimedia_wiktionary_text_sharealike"
        and rights.get("attribution_required") is True
        and rights.get("share_alike") is True
        and rights.get("contributor_history_required") is True
        and rights.get("additional_attribution_required") is True
        and rights.get("non_text_media_included") is False
        and "cc0_wikidict_alignment_seed" in rights.get("separate_from_license_planes", []),
        "source_lock_rights",
        "Wiktionary rights plane is invalid",
    )
    debt_codes = {row.get("code") for row in top["debts"] if isinstance(row, Mapping)}
    _require(
        debt_codes
        == {
            "wiktionary_edition_is_not_entry_language",
            "non_english_extractor_coverage_unequal",
            "xml_dump_adapter_upstream_deprecated",
            "source_availability_is_not_lexical_coverage_or_absence",
        },
        "source_lock_debt",
        "Wiktionary debt closure is invalid",
    )
    _validate_capacity(top["capacity"], custody["cohort_total_bytes"])
    _validate_acquisition_false(top["acquisition"])
    _validate_manifest_digest(top)
    return copy.deepcopy(dict(top))


def validate_tatoeba_source_lock(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate the exact mutable 33-member Tatoeba metadata lock."""

    top = _closed(
        value,
        (
            "schema_version",
            "lock_id",
            "source_family",
            "truth_status",
            "selected_at",
            "cohort",
            "authority",
            "languages",
            "publisher_digest",
            "rights",
            "capacity",
            "members",
            "expected_total_bytes",
            "debts",
            "acquisition",
            "manifest_sha256",
        ),
        "source_lock_fields",
    )
    _require(
        top["schema_version"] == SOURCE_LOCK_SCHEMA
        and top["lock_id"] == "source-lock:tatoeba:core-six:weekly-20260711"
        and top["source_family"] == "tatoeba_per_language_weekly_exports"
        and top["truth_status"]
        == "mutable_metadata_locked_human_authority_required_no_source_bytes_acquired",
        "source_lock_identity",
        "Tatoeba lock identity is invalid",
    )
    selected_at = _parse_instant(top["selected_at"], "source_lock_time")
    cohort = _closed(
        top["cohort"],
        ("kind", "value", "mutable", "observed_at", "expires_at", "drift_policy"),
        "source_lock_cohort",
    )
    observed_at = _parse_instant(cohort["observed_at"], "source_lock_time")
    expires_at = _parse_instant(cohort["expires_at"], "source_lock_time")
    _require(
        cohort["kind"] == "mutable_weekly_transport_cohort"
        and cohort["value"] == "2026-07-11"
        and cohort["mutable"] is True
        and selected_at == observed_at
        and expires_at > observed_at,
        "source_lock_cohort",
        "Tatoeba cohort boundary is invalid",
    )
    language_rows = top["languages"]
    _require(
        isinstance(language_rows, list)
        and [row.get("hapa_language") for row in language_rows] == list(CORE_LANGUAGES)
        and {row.get("hapa_language"): row.get("source_language") for row in language_rows}
        == TATOEBA_LANGUAGE_CODES,
        "source_lock_language_scope",
        "Tatoeba language mapping is invalid",
    )
    mandarin = next(row for row in language_rows if row["hapa_language"] == "zh")
    _require(
        mandarin.get("scope") == "Mandarin_only_not_all_Chinese"
        and mandarin.get("scope_status") == "human_product_authority_required",
        "source_lock_language_scope",
        "cmn may only represent a Human-authorized Mandarin slice",
    )
    publisher = _closed(
        top["publisher_digest"],
        (
            "status",
            "algorithm",
            "value",
            "transport_validators_are_cryptographic_digests",
            "agent_waiver_allowed",
            "authority_gate",
        ),
        "source_lock_publisher_digest",
    )
    _require(
        publisher["status"] == "not_published"
        and publisher["algorithm"] is None
        and publisher["value"] is None
        and publisher["transport_validators_are_cryptographic_digests"] is False
        and publisher["agent_waiver_allowed"] is False
        and publisher["authority_gate"]
        == "explicit_human_protocol_decision_required_before_acquisition",
        "source_lock_publisher_digest",
        "Tatoeba checksum debt may not be auto-waived",
    )
    members = top["members"]
    _require(isinstance(members, list) and len(members) == 33, "source_lock_members", "Tatoeba lock must contain 33 members")
    member_fields = (
        "member_id",
        "role",
        "hapa_languages",
        "source_languages",
        "filename",
        "url",
        "expected_bytes",
        "last_modified",
        "etag",
    )
    roles = Counter()
    identifiers = set()
    pairs = set()
    source_to_hapa = {source: hapa for hapa, source in TATOEBA_LANGUAGE_CODES.items()}
    for member in members:
        row = _closed(member, member_fields, "source_lock_member")
        identifier = row["member_id"]
        _require(isinstance(identifier, str) and identifier not in identifiers, "source_lock_member", "Tatoeba member IDs must be unique")
        identifiers.add(identifier)
        role = row["role"]
        roles[role] += 1
        _require(
            role in {"sentences_detailed", "sentence_base_lineage", "sentence_tags", "direct_pair_links"}
            and isinstance(row["expected_bytes"], int)
            and row["expected_bytes"] > 0
            and isinstance(row["url"], str)
            and row["url"].startswith("https://downloads.tatoeba.org/exports/per_language/")
            and row["url"].endswith("/" + row["filename"])
            and STRONG_ETAG.fullmatch(row["etag"]) is not None,
            "source_lock_member",
            "Tatoeba member transport metadata is invalid",
        )
        try:
            modified = parsedate_to_datetime(row["last_modified"])
        except (TypeError, ValueError) as exc:
            raise SourceLockError("source_lock_member", "Tatoeba Last-Modified is invalid") from exc
        _require(
            modified.astimezone(timezone.utc).date().isoformat() == "2026-07-11",
            "source_lock_member",
            "Tatoeba member is outside the locked weekly cohort",
        )
        source_languages = row["source_languages"]
        hapa_languages = row["hapa_languages"]
        _require(
            isinstance(source_languages, list)
            and isinstance(hapa_languages, list)
            and [source_to_hapa.get(code) for code in source_languages] == hapa_languages,
            "source_lock_language_scope",
            "Tatoeba member language mapping is invalid",
        )
        if role == "direct_pair_links":
            _require(
                len(source_languages) == 2
                and source_languages == sorted(source_languages)
                and row["filename"] == "%s-%s_links.tsv.bz2" % tuple(source_languages),
                "source_lock_pair",
                "Tatoeba pair member is not the exact unordered direct pair",
            )
            pairs.add(tuple(source_languages))
        else:
            _require(len(source_languages) == 1 and len(hapa_languages) == 1, "source_lock_member", "Tatoeba language member is invalid")
            source = source_languages[0]
            suffix = {
                "sentences_detailed": "sentences_detailed",
                "sentence_base_lineage": "sentences_base",
                "sentence_tags": "tags",
            }[role]
            _require(row["filename"] == "%s_%s.tsv.bz2" % (source, suffix), "source_lock_member", "Tatoeba language member filename is invalid")
        first_source = source_languages[0]
        _require(
            row["url"]
            == "https://downloads.tatoeba.org/exports/per_language/%s/%s"
            % (first_source, row["filename"]),
            "source_lock_member",
            "Tatoeba member URL is invalid",
        )
    source_codes = sorted(TATOEBA_LANGUAGE_CODES.values())
    expected_pairs = {
        (source_codes[left], source_codes[right])
        for left in range(len(source_codes))
        for right in range(left + 1, len(source_codes))
    }
    _require(
        roles
        == Counter(
            {
                "sentences_detailed": 6,
                "sentence_base_lineage": 6,
                "sentence_tags": 6,
                "direct_pair_links": 15,
            }
        )
        and pairs == expected_pairs,
        "source_lock_pair",
        "Tatoeba role or direct-pair closure is invalid",
    )
    _require(
        top["expected_total_bytes"] == 79226214
        and sum(row["expected_bytes"] for row in members) == top["expected_total_bytes"],
        "source_lock_total",
        "Tatoeba byte total is invalid",
    )
    rights = top["rights"]
    _require(
        rights.get("license_plane") == "tatoeba_sentence_per_record_attribution"
        and rights.get("default_expression") == "CC-BY-2.0-FR"
        and rights.get("conservative_default_applied") is True
        and rights.get("sentence_id_required") is True
        and rights.get("username_required") is True
        and rights.get("exact_license_and_modification_state_required") is True
        and rights.get("audio_included") is False
        and rights.get("experimental_user_review_export_included") is False
        and rights.get("frequency_comparability_claimed") is False,
        "source_lock_rights",
        "Tatoeba rights plane is invalid",
    )
    debts = top["debts"]
    debt_codes = {row.get("code") for row in debts if isinstance(row, Mapping)}
    _require(
        debt_codes
        == {
            "publisher_checksum_not_published",
            "hapa_zh_maps_to_cmn_mandarin_only",
            "weekly_urls_are_mutable",
            "sparse_pairs_are_not_absence_or_frequency_evidence",
        }
        and all(row.get("automatic_waiver_allowed") is False for row in debts),
        "source_lock_debt",
        "Tatoeba typed debt closure is invalid",
    )
    _validate_capacity(top["capacity"], top["expected_total_bytes"])
    _validate_acquisition_false(top["acquisition"], tatoeba=True)
    _validate_manifest_digest(top)
    return copy.deepcopy(dict(top))


def validate_wiktextract_toolchain_lock(value: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate exact offline fixture acceptance and production blockers."""

    top = _closed(
        value,
        (
            "schema_version",
            "lock_id",
            "truth_status",
            "source_lock_id",
            "artifact_inventory",
            "sources",
            "runtime",
            "wheel_lock",
            "execution_profile",
            "language_support",
            "rights",
            "debts",
            "fixture_execution_eligible",
            "production_execution_eligible",
            "execution_eligible",
            "source_bytes_scope",
            "source_bytes_acquired",
            "manifest_sha256",
        ),
        "toolchain_lock_fields",
    )
    _require(
        top["schema_version"] == TOOLCHAIN_LOCK_SCHEMA
        and top["lock_id"] == "toolchain-lock:wiktextract:core-six:e62056b1"
        and top["source_lock_id"] == "source-lock:wiktionary:core-six:20260701"
        and top["truth_status"]
        == "offline_fixture_acceptance_verified_production_blocked"
        and top["fixture_execution_eligible"] is True
        and top["production_execution_eligible"] is False
        and top["execution_eligible"] is False
        and top["source_bytes_scope"] == "production_wiktionary_dump"
        and top["source_bytes_acquired"] is False,
        "toolchain_lock_identity",
        "Wiktextract toolchain lock identity is invalid",
    )
    inventory = _closed(
        top["artifact_inventory"],
        (
            "path",
            "manifest_sha256",
            "inventory_sha256",
            "artifact_count",
            "closed_missing_extra_and_symlink_policy",
            "custody",
        ),
        "toolchain_lock_inventory",
    )
    _require(
        inventory["path"] == "toolchain/wiktextract/manifest.json"
        and inventory["manifest_sha256"]
        == "9f1f9860324adae2aaf335e6f505dd4fc5a7b3ce26d2085d8c9f73a00493a2ea"
        and inventory["inventory_sha256"]
        == "95f9155c52cbb37be4c1b8e2dffbd2e48502800f2b7271202e3affe42b924197"
        and inventory["artifact_count"] == 184
        and inventory["closed_missing_extra_and_symlink_policy"] is True
        and inventory["custody"] == "repository_checkout_not_application_package",
        "toolchain_lock_inventory",
        "toolchain artifact inventory is invalid",
    )
    sources = top["sources"]
    _require(
        isinstance(sources, list) and len(sources) == 3,
        "toolchain_lock_source",
        "toolchain must contain three pinned source archives",
    )
    expected_sources = (
        (
            "wiktextract",
            "1.99.7",
            WIKTEXTRACT_COMMITS["wiktextract"],
            "96c5df900df12d62b0de8c3cae74bfc8daa19fff",
            8590907,
            "221293c1a43c974c1a617646fdd457c598e5ae0cc4fd7d0bf899cf311c650693",
            "MIT",
        ),
        (
            "wikitextprocessor",
            "0.4.96",
            WIKTEXTRACT_COMMITS["wikitextprocessor"],
            "2b58caa9804bd01b096d6e276d4a9974dd413107",
            2478100,
            "a44cbd1ec7378038aa4c27399014d06e1ba724a29a1b991835f2c35fc2fa4d1a",
            "MIT-with-bundled-Scribunto-GPL-2.0-or-later-and-MIT-exceptions",
        ),
        (
            "mediawiki-extensions-Scribunto",
            None,
            WIKTEXTRACT_COMMITS["mediawiki-extensions-Scribunto"],
            "ed676ff27e02357c194fac8f2f99675bd09c5094",
            1122605,
            "84165d66bfa4f6234213b97b4ddaca841ba92ea61e2185caec08dbb739bc2819",
            "GPL-2.0-or-later-with-named-MIT-exceptions",
        ),
    )
    observed_sources = tuple(
        (
            row.get("name"),
            row.get("version"),
            row.get("commit_oid"),
            row.get("tree_oid"),
            row.get("archive_bytes"),
            row.get("archive_sha256"),
            row.get("license_expression"),
        )
        for row in sources
        if isinstance(row, Mapping)
    )
    _require(
        observed_sources == expected_sources
        and all(
            isinstance(row.get("repository_url"), str)
            and isinstance(row.get("archive_path"), str)
            and row["commit_oid"] in row["archive_path"]
            for row in sources
        ),
        "toolchain_lock_source",
        "toolchain source archive closure is invalid",
    )
    runtime = top["runtime"]
    _require(
        runtime.get("python_version") == "3.12.11"
        and runtime.get("implementation") == "CPython"
        and runtime.get("target_platform") == "macos-arm64"
        and runtime.get("platform_tag") == "macosx-11.0-arm64"
        and runtime.get("soabi") == "cpython-312-darwin"
        and runtime.get("artifact_bytes") == 15629015
        and runtime.get("artifact_sha256")
        == "bbf0c85d09a8173e50d18a0198f14d1de91eab17a593ccf9445f214fb0555547"
        and runtime.get("executable_sha256")
        == "1699bf8aa705a8bb71613bef5cdd7d7c8c9d9a188a841f41679aa9b5830b8f60"
        and runtime.get("isolation") == "separate_from_application_python"
        and runtime.get("application_python_is_execution_authority") is False,
        "toolchain_lock_runtime",
        "toolchain runtime debt is invalid",
    )
    wheels = top["wheel_lock"]
    _require(
        wheels.get("status") == "offline_hash_lock_verified"
        and wheels.get("offline_install_required") is True
        and wheels.get("package_index_allowed_during_install") is False
        and wheels.get("require_hashes") is True
        and wheels.get("only_binary") is True
        and wheels.get("runtime_wheel_count") == 29
        and wheels.get("wheelhouse_artifact_count") == 31
        and wheels.get("retained_license_notice_count") == 68
        and wheels.get("runtime_lock_sha256")
        == "99dfdc17e245efd41d442a8a3cf637dabd9551583d4128e9820b904000ba7b56"
        and wheels.get("build_lock_sha256")
        == "83f111e093bad00e18d8ee645a55359e4a3b9ea26a1b2d8b91776712a0db30fb"
        and wheels.get("all_transitive_hashes_and_notices_closed_by_artifact_inventory")
        is True
        and wheels.get("clean_offline_install_proven") is True
        and wheels.get("repeated_root_wheel_builds_byte_identical") is True
        and wheels.get("root_wheels")
        == [
            {
                "filename": "wikitextprocessor-0.4.96-py3-none-any.whl",
                "sha256": "29fac0909fa05577a299755fa26ab3b60b61c461dc683cd744e34e2435599d09",
            },
            {
                "filename": "wiktextract-1.99.7-py3-none-any.whl",
                "sha256": "223c8bee3018895bec4f5d283673f5acd6f635471a3aea67efd595e5b9106afb",
            },
        ],
        "toolchain_lock_wheels",
        "offline wheel closure is invalid",
    )
    execution = top["execution_profile"]
    _require(
        execution.get("fixture_status")
        == "verified_twice_with_differential_vocabulary_and_tiny_full_dump"
        and execution.get("production_status") == "blocked"
        and execution.get("controller_process_count") == 1
        and execution.get("worker_process_count") == 0
        and execution.get("page_mode_bypasses_worker_pool") is True
        and execution.get("full_dump_num_processes_one_is_inline") is True
        and execution.get("thesaurus_num_processes_one_is_inline") is True
        and execution.get("offline_bzip2_backend") == "python_bz2_open_forced"
        and execution.get("offline_interwiki_behavior")
        == "typed_warning_requires_siteinfo_companion"
        and execution.get("offline_wikidata_behavior") == "OfflineDependencyError"
        and execution.get("offline_commons_redirect_behavior")
        == "fixture_not_applicable_no_audio_records_production_requires_local_redirect_map"
        and execution.get("sandbox_profile")
        == "(version 1)(allow default)(deny network*)(deny process-fork)"
        and execution.get("trusted_launcher")
        == "hapa_language.wiktextract_launcher"
        and execution.get("trusted_fixture_boundary")
        == "hapa_language.wiktextract_fixture_boundary"
        and execution.get("trusted_supervisor")
        == "hapa_language.wiktextract_supervisor"
        and execution.get("launcher_current_boundary_custody_manifest_bound") is True
        and execution.get(
            "complete_execution_boundary_current_custody_manifest_bound"
        )
        is True
        and execution.get("historical_release_packet_executable_authority")
        is False
        and execution.get("direct_harness_execution_allowed") is False
        and execution.get("checkout_owned_executable_code_imported") is False
        and execution.get("mutable_module_global_launch_capability_absent") is True
        and execution.get("fresh_isolated_package_child_process") is True
        and execution.get(
            "parent_process_function_replacement_cannot_supply_receipt"
        )
        is True
        and execution.get("application_executor_callback_absent_from_success_path")
        is True
        and execution.get(
            "trusted_launcher_process_interpreter_stdlib_and_os_boundary_assumed_intact"
        )
        is True
        and execution.get(
            "arbitrary_code_execution_inside_trusted_launcher_process_resisted"
        )
        is False
        and execution.get("independent_checkout_reverification_before_supervision")
        is True
        and execution.get("descriptor_staged_inputs_and_inert_references") is True
        and execution.get("sealed_runtime_environment_reconstructed") is True
        and execution.get("sealed_runtime_environment_file_count") == 4798
        and execution.get("sealed_runtime_environment_file_inventory_sha256")
        == "92352f482f7335d825324ac2738ca0d867612925c667b349b3e2a90113a95d4c"
        and execution.get("sealed_distribution_inventory_sha256")
        == "ee001d46d0a2ca2a8f9a07a88df729c70b7e23d016b9cac4b48c8252a4db43d5"
        and execution.get("exact_expected_sealed_environment_verified_pre_and_post")
        is True
        and execution.get("descriptor_postflight_no_follow_fd_hash_and_path_identity")
        is True
        and execution.get(
            "complete_receipt_validated_before_intent_receipt_commit_publication"
        )
        is True
        and execution.get("closed_output_directory_before_receipt_publication")
        is True
        and execution.get(
            "claimed_output_no_follow_descriptor_hash_and_path_identity"
        )
        is True
        and execution.get("claimed_output_single_link_regular_mode_0600") is True
        and execution.get("claimed_output_exact_role_filename_bytes_sha256")
        is True
        and execution.get("claimed_outputs_rechecked_across_receipt_publication")
        is True
        and execution.get("receipt_control_files_direct_final_name_no_clobber")
        is True
        and execution.get(
            "receipt_control_files_device_inode_mode_link_count_length_sha256_verified"
        )
        is True
        and execution.get(
            "receipt_control_file_and_directory_fsync_each_transition"
        )
        is True
        and execution.get("commit_binds_directory_intent_receipt_and_outputs")
        is True
        and execution.get("committed_publication_reverified_before_success")
        is True
        and execution.get(
            "committed_publication_recovery_reverifies_after_directory_fsync"
        )
        is True
        and execution.get("publication_failure_preserves_transaction_for_recovery")
        is True
        and execution.get("receipt_protocol_has_no_unlink_rename_or_replace")
        is True
        and execution.get("stage_cleanup_gates_publication_transaction") is True
        and execution.get("network_during_install") is False
        and execution.get("network_during_extraction") is False
        and execution.get("package_index_during_install") is False
        and "hapa_language.wiktextract_launcher"
        in execution.get("command_template", "")
        and execution.get("input_and_output_cap_bytes") == 67108864
        and execution.get("aggregate_output_limit_bytes") == 67108864
        and execution.get("cpu_soft_limit_seconds") == 300
        and execution.get("wall_deadline_seconds") == 300
        and execution.get("open_file_soft_limit") == 256
        and execution.get("process_tree_rss_limit_bytes") == 1073741824
        and execution.get("process_tree_rss_supervisor_enforced") is True
        and execution.get("process_tree_rss_sampling_backend")
        == "macos_libproc_proc_listchildpids_proc_pidinfo"
        and execution.get("process_tree_rss_poll_interval_ms") == 50
        and execution.get("recursive_descendants_accounted") is True
        and execution.get("isolated_process_group_terminated_on_breach") is True
        and execution.get("partial_output_cleanup_on_failure") is True
        and execution.get("address_space_limit_enforced") is False
        and execution.get("japanese_entry_language_postfilter_required") is True
        and execution.get("environment")
        == {
            "PATH": "<staged-runtime-bin-only>",
            "PYTHONPATH": "<staged-site-packages-only>",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TZ": "UTC",
            "WTP_FIXED_TIMESTAMP": "2026-07-01T00:00:00Z",
            "WTP_OFFLINE": "1",
        },
        "toolchain_lock_execution",
        "toolchain deterministic execution plan is invalid",
    )
    _require(
        [row.get("edition") for row in top["language_support"]]
        == list(CORE_LANGUAGES)
        and all(row.get("eligible_records") == 1 for row in top["language_support"])
        and all(SHA256.fullmatch(row.get("canonical_sha256", "")) for row in top["language_support"])
        and top["language_support"][0].get("top_level_keys")
        == ["lang", "lang_code", "pos", "senses", "word"]
        and all(
            row.get("top_level_keys")
            == ["lang", "lang_code", "pos", "pos_title", "senses", "word"]
            for row in top["language_support"][1:]
        ),
        "toolchain_lock_language",
        "toolchain language verification debt is invalid",
    )
    debt_codes = {row.get("code") for row in top["debts"] if isinstance(row, Mapping)}
    _require(
        debt_codes
        == {
            "locked_dump_template_module_dependency_fixed_point_not_acquired",
            "locked_namespacesv2_siteinfo_companion_not_acquired",
            "locked_commons_sound_redirect_map_not_acquired",
            "production_scale_extraction_and_memory_envelope_not_proven",
            "production_streaming_sharded_checkpointed_canonicalization_not_proven",
        }
        and {row.get("authority") for row in top["debts"]}
        == {"verified_source_acquisition", "bounded_acceptance_run"}
        and top["rights"].get("toolchain_license_plane")
        == "mixed_MIT_GPL-2.0-or-later_and_named_MIT_exceptions"
        and top["rights"].get("nltk_words_policy")
        == "public_domain_exact_words_zip_en_fileid"
        and top["rights"].get("license_notices_retained") is True,
        "toolchain_lock_debt",
        "toolchain debt closure is invalid",
    )
    _validate_manifest_digest(top)
    return copy.deepcopy(dict(top))


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        _require(path.is_file() and not path.is_symlink(), "source_lock_resource", "source-lock resource is unsafe")
        value = json.loads(path.read_text(encoding="utf-8"))
    except SourceLockError:
        raise
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise SourceLockError("source_lock_resource", "source-lock resource is unavailable") from exc
    _require(isinstance(value, dict), "source_lock_resource", "source-lock resource is invalid")
    return value


def load_source_lock_bundle(data_root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Load and validate the three committed locks without touching runtime state."""

    root = Path(data_root) if data_root is not None else asset_root("data")
    lock_root = root / "source-locks"
    raw = {name: _load_json(lock_root / filename) for name, filename in MANIFEST_FILENAMES.items()}
    return {
        "wiktionary": validate_wiktionary_source_lock(raw["wiktionary"]),
        "tatoeba": validate_tatoeba_source_lock(raw["tatoeba"]),
        "wiktextract": validate_wiktextract_toolchain_lock(raw["wiktextract"]),
    }


def evaluate_tatoeba_source_lock(
    value: Mapping[str, Any],
    *,
    at: Optional[datetime] = None,
    observed_members: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Purely evaluate expiry and optional transport drift.

    An unexpired, matching lock still cannot authorize acquisition because the
    publisher-checksum and Mandarin-scope decisions belong to a Human gate.
    """

    lock = validate_tatoeba_source_lock(value)
    instant = at or datetime.now(timezone.utc).replace(microsecond=0)
    _require(isinstance(instant, datetime) and instant.utcoffset() is not None, "source_lock_time", "evaluation time must be timezone aware")
    instant = instant.astimezone(timezone.utc)
    expiry = _parse_instant(lock["cohort"]["expires_at"], "source_lock_time")
    reasons = []
    drifted_members = []
    expected = {row["member_id"]: row for row in lock["members"]}
    if observed_members is not None:
        observed = {}
        duplicate = False
        for row in observed_members:
            identifier = row.get("member_id") if isinstance(row, Mapping) else None
            if not isinstance(identifier, str) or identifier in observed:
                duplicate = True
                continue
            observed[identifier] = row
        if duplicate:
            reasons.append("cohort_observation_duplicate_member")
        missing = sorted(set(expected) - set(observed))
        extra = sorted(set(observed) - set(expected))
        if missing:
            reasons.append("cohort_member_missing")
            drifted_members.extend(missing)
        if extra:
            reasons.append("cohort_member_extra")
            drifted_members.extend(extra)
        for identifier in sorted(set(expected) & set(observed)):
            expected_row = expected[identifier]
            observed_row = observed[identifier]
            content_length = observed_row.get("expected_bytes", observed_row.get("content_length"))
            if any(
                (
                    observed_row.get("url") != expected_row["url"],
                    content_length != expected_row["expected_bytes"],
                    observed_row.get("last_modified") != expected_row["last_modified"],
                    observed_row.get("etag") != expected_row["etag"],
                )
            ):
                drifted_members.append(identifier)
        if drifted_members and "cohort_transport_metadata_drift" not in reasons:
            reasons.append("cohort_transport_metadata_drift")
    expired = instant >= expiry
    if expired:
        reasons.insert(0, "cohort_lock_expired_relock_required")
    drifted = bool(drifted_members) or "cohort_observation_duplicate_member" in reasons
    if expired:
        state = "expired_relock_required"
    elif drifted:
        state = "drifted_relock_required"
    else:
        state = "locked_human_authority_required"
        reasons.extend(
            [
                "publisher_checksum_human_protocol_decision_required",
                "mandarin_scope_human_product_decision_required",
            ]
        )
    return {
        "lock_id": lock["lock_id"],
        "manifest_sha256": lock["manifest_sha256"],
        "evaluated_at": instant.isoformat().replace("+00:00", "Z"),
        "expires_at": lock["cohort"]["expires_at"],
        "state": state,
        "lock_current": not expired and not drifted,
        "cohort_expired": expired,
        "cohort_drifted": drifted,
        "drifted_member_ids": sorted(set(drifted_members)),
        "reason_codes": reasons,
        "acquisition_eligible": False,
        "human_authority_recorded": False,
        "network_used": False,
        "state_mutated": False,
    }


def source_lock_status(
    *,
    data_root: Optional[Path] = None,
    toolchain_root: Optional[Path] = None,
    at: Optional[datetime] = None,
    observed_tatoeba_members: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return one pure UI/API/CLI-ready status projection."""

    resolved_data_root = Path(data_root) if data_root is not None else asset_root("data")
    bundle = load_source_lock_bundle(resolved_data_root)
    instant = at or datetime.now(timezone.utc).replace(microsecond=0)
    tatoeba = evaluate_tatoeba_source_lock(
        bundle["tatoeba"], at=instant, observed_members=observed_tatoeba_members
    )
    wiktionary = bundle["wiktionary"]
    toolchain = bundle["wiktextract"]
    checkout_root = (
        Path(toolchain_root)
        if toolchain_root is not None
        else resolved_data_root.parent / "toolchain" / "wiktextract"
    )
    checkout_failure_code = None
    try:
        checkout_inventory = verify_wiktextract_artifact_inventory(
            checkout_root,
            expected_manifest_sha256=toolchain["artifact_inventory"][
                "manifest_sha256"
            ],
        )
    except (OSError, WiktextractToolchainError) as exc:
        checkout_inventory = None
        checkout_failure_code = getattr(
            exc, "code", "wiktextract_inventory_unavailable"
        )
    checkout_verified = checkout_inventory is not None
    result = {
        "ok": True,
        "schema_version": STATUS_SCHEMA,
        "evaluated_at": instant.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "read_only": True,
        "network_used": False,
        "state_mutated": False,
        "source_bytes_acquired": False,
        "human_authority_claimed": False,
        "locks": {
            "wiktionary": {
                "lock_id": wiktionary["lock_id"],
                "state": "locked_metadata_only_acquisition_not_started",
                "manifest_sha256": wiktionary["manifest_sha256"],
                "member_count": wiktionary["custody"]["artifact_member_count"],
                "edition_relation_count": wiktionary["custody"]["relation_count"],
                "expected_total_bytes": wiktionary["custody"]["cohort_total_bytes"],
                "expected_metadata_bytes": wiktionary["custody"]["metadata_total_bytes"],
                "expected_xml_bytes": wiktionary["custody"]["xml_total_bytes"],
                "dumpstatus_jobs": {
                    row["hapa_language"]: row["dumpstatus_job"]
                    for row in wiktionary["members"]
                },
                "siteinfo2_extraction_dependency": {
                    "status": wiktionary["extraction_dependency_recommendation"]["status"],
                    "member_count": wiktionary["extraction_dependency_recommendation"]["member_count"],
                    "expected_total_bytes": wiktionary["extraction_dependency_recommendation"]["expected_total_bytes"],
                    "included_in_source_custody_cohort": False,
                    "acquisition_allowed_by_this_lock": False,
                },
                "license_plane": wiktionary["rights"]["license_plane"],
                "publisher_digest_status": wiktionary["publisher_digest"]["status"],
                "debt_codes": [row["code"] for row in wiktionary["debts"]],
                "acquisition_eligible": False,
            },
            "tatoeba": {
                **tatoeba,
                "member_count": len(bundle["tatoeba"]["members"]),
                "expected_total_bytes": bundle["tatoeba"]["expected_total_bytes"],
                "license_plane": bundle["tatoeba"]["rights"]["license_plane"],
                "publisher_digest_status": bundle["tatoeba"]["publisher_digest"]["status"],
                "mandarin_scope": "cmn_Mandarin_only_not_all_Chinese",
                "debt_codes": [row["code"] for row in bundle["tatoeba"]["debts"]],
            },
            "wiktextract": {
                "lock_id": toolchain["lock_id"],
                "state": (
                    toolchain["truth_status"]
                    if checkout_verified
                    else "checkout_custody_unverified_production_blocked"
                ),
                "manifest_sha256": toolchain["manifest_sha256"],
                "checkout_custody_verified": checkout_verified,
                "checkout_custody_failure_code": checkout_failure_code,
                "checkout_inventory_sha256": (
                    checkout_inventory["inventory_sha256"]
                    if checkout_inventory is not None
                    else None
                ),
                "source_commits": {row["name"]: row["commit_oid"] for row in toolchain["sources"]},
                "runtime": toolchain["runtime"]["python_version"],
                "wheel_lock_status": toolchain["wheel_lock"]["status"],
                "wheel_count": toolchain["wheel_lock"]["runtime_wheel_count"],
                "debt_codes": [row["code"] for row in toolchain["debts"]],
                "fixture_execution_eligible": (
                    toolchain["fixture_execution_eligible"] and checkout_verified
                ),
                "fixture_process_tree_rss_enforced": toolchain["execution_profile"][
                    "process_tree_rss_supervisor_enforced"
                ],
                "fixture_process_tree_rss_limit_bytes": toolchain[
                    "execution_profile"
                ]["process_tree_rss_limit_bytes"],
                "production_execution_eligible": False,
                "execution_eligible": False,
            },
        },
    }
    result["status_sha256"] = hashlib.sha256(canonical_json(result).encode("utf-8")).hexdigest()
    return result
