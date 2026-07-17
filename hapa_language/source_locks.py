"""Deterministic, non-acquiring source locks for independent evidence.

The committed manifests close source selection, transport metadata, rights,
capacity policy, and typed debt.  They never fetch corpus bytes, manufacture a
publisher checksum, approve a Mandarin product scope, or make an extractor
wheelhouse appear complete.  Runtime drift evaluation is pure and read-only.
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


SOURCE_LOCK_SCHEMA = "hapa.language.source-lock.v1"
TOOLCHAIN_LOCK_SCHEMA = "hapa.language.wiktextract-toolchain-lock.v1"
STATUS_SCHEMA = "hapa.language.source-lock-status.v1"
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
        "586087d73df7404df4a79408380b6e918cea089abcb9fb7e3ddb57beb744b647"
    ),
    "source-lock:tatoeba:core-six:weekly-20260711": (
        "003163484e70a77af10b1a3cb0cca0f60352e3cf31f880a8f09d8a5fea15ae16"
    ),
    "toolchain-lock:wiktextract:core-six:e62056b1": (
        "3e0b67695de42c0fdf39ef56e948b2e8e4ee5239951cbd0771a1d77f13249f94"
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
    """Validate the exact six-member dated Wiktionary metadata lock."""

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
    _require(isinstance(members, list) and len(members) == 6, "source_lock_members", "Wiktionary lock must contain six members")
    observed = []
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
        "publisher_digest_url",
    )
    for member in members:
        row = _closed(member, member_fields, "source_lock_member")
        language = row["hapa_language"]
        edition = row["source_edition"]
        filename = "%s-20260701-pages-articles.xml.bz2" % edition
        base = "https://dumps.wikimedia.org/%s/20260701" % edition
        _require(
            row["member_id"] == "wiktionary:%s:20260701:pages-articles" % language
            and row["role"] == "pages_articles_xml_bz2"
            and row["filename"] == filename
            and row["url"] == "%s/%s" % (base, filename)
            and "/latest/" not in row["url"]
            and row["dumpstatus_url"] == "%s/dumpstatus.json" % base
            and row["dumpstatus_job"] == "articlesdump"
            and row["dumpstatus_expected"] == "done"
            and row["publisher_digest_url"] == "%s/%s-20260701-sha1sums.txt" % (base, edition)
            and isinstance(row["expected_bytes"], int)
            and SHA1.fullmatch(row["publisher_sha1"]) is not None,
            "source_lock_member",
            "Wiktionary member metadata is invalid",
        )
        observed.append((language, edition, row["expected_bytes"], row["publisher_sha1"]))
    _require(tuple(observed) == WIKTIONARY_MEMBERS, "source_lock_member", "Wiktionary member selection drifted")
    _require(
        top["expected_total_bytes"] == 2161677694
        and sum(row["expected_bytes"] for row in members) == top["expected_total_bytes"],
        "source_lock_total",
        "Wiktionary byte total is invalid",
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
    _validate_capacity(top["capacity"], top["expected_total_bytes"])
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
    """Validate pinned sources while preserving every unavailable hash as debt."""

    top = _closed(
        value,
        (
            "schema_version",
            "lock_id",
            "truth_status",
            "source_lock_id",
            "sources",
            "runtime",
            "wheel_lock",
            "execution_profile",
            "language_support",
            "rights",
            "debts",
            "execution_eligible",
            "source_bytes_acquired",
            "manifest_sha256",
        ),
        "toolchain_lock_fields",
    )
    _require(
        top["schema_version"] == TOOLCHAIN_LOCK_SCHEMA
        and top["lock_id"] == "toolchain-lock:wiktextract:core-six:e62056b1"
        and top["source_lock_id"] == "source-lock:wiktionary:core-six:20260701"
        and top["truth_status"] == "pinned_source_plan_blocked_on_offline_wheelhouse"
        and top["execution_eligible"] is False
        and top["source_bytes_acquired"] is False,
        "toolchain_lock_identity",
        "Wiktextract toolchain lock identity is invalid",
    )
    sources = top["sources"]
    _require(isinstance(sources, list) and len(sources) == 2, "toolchain_lock_source", "toolchain must contain two pinned sources")
    for source in sources:
        _require(
            source.get("name") in WIKTEXTRACT_COMMITS
            and source.get("commit_oid") == WIKTEXTRACT_COMMITS[source["name"]]
            and source.get("source_archive_sha256") is None
            and source.get("source_archive_digest_status")
            == "not_acquired_required_before_execution"
            and source.get("license_expression") == "MIT"
            and source["commit_oid"] in source.get("pinned_tree_url", "")
            and source["commit_oid"] in source.get("license_url", ""),
            "toolchain_lock_source",
            "toolchain source pin or digest debt is invalid",
        )
    runtime = top["runtime"]
    _require(
        runtime.get("required_python_series") == "3.12"
        and runtime.get("isolation") == "separate_from_application_python"
        and runtime.get("runtime_artifact_sha256") is None
        and runtime.get("runtime_digest_status")
        == "unselected_required_before_execution"
        and runtime.get("application_python_is_execution_authority") is False,
        "toolchain_lock_runtime",
        "toolchain runtime debt is invalid",
    )
    wheels = top["wheel_lock"]
    _require(
        wheels.get("status") == "unmaterialized_typed_debt"
        and wheels.get("offline_install_required") is True
        and wheels.get("package_index_allowed_during_install") is False
        and wheels.get("require_hashes") is True
        and wheels.get("transitive_wheels") == []
        and wheels.get("lock_sha256") is None
        and wheels.get("debt_code")
        == "transitive_wheel_hashes_unavailable_not_acquired",
        "toolchain_lock_wheels",
        "unavailable wheel hashes must remain explicit typed debt",
    )
    execution = top["execution_profile"]
    _require(
        execution.get("status") == "planned_not_executed"
        and execution.get("process_count") == 1
        and execution.get("network_during_install") is False
        and execution.get("network_during_extraction") is False
        and execution.get("package_index_during_install") is False
        and execution.get("command_template") is None
        and execution.get("command_status")
        == "blocked_until_pinned_help_and_golden_fixtures_are_retained"
        and execution.get("environment")
        == {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "0", "TZ": "UTC"},
        "toolchain_lock_execution",
        "toolchain deterministic execution plan is invalid",
    )
    _require(
        [row.get("edition") for row in top["language_support"]] == list(CORE_LANGUAGES)
        and all(
            row.get("status") == "pinned_source_declared_golden_fixture_required"
            for row in top["language_support"]
        ),
        "toolchain_lock_language",
        "toolchain language verification debt is invalid",
    )
    debt_codes = {row.get("code") for row in top["debts"] if isinstance(row, Mapping)}
    _require(
        debt_codes
        == {
            "source_archive_hashes_unavailable_not_acquired",
            "python_3_12_runtime_hash_unavailable",
            "transitive_wheel_hashes_unavailable_not_acquired",
            "exact_command_and_six_edition_golden_outputs_unverified",
            "offline_clean_install_not_proven",
        }
        and all(row.get("status") == "blocks_execution" for row in top["debts"]),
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
    at: Optional[datetime] = None,
    observed_tatoeba_members: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return one pure UI/API/CLI-ready status projection."""

    bundle = load_source_lock_bundle(data_root)
    instant = at or datetime.now(timezone.utc).replace(microsecond=0)
    tatoeba = evaluate_tatoeba_source_lock(
        bundle["tatoeba"], at=instant, observed_members=observed_tatoeba_members
    )
    wiktionary = bundle["wiktionary"]
    toolchain = bundle["wiktextract"]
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
                "member_count": len(wiktionary["members"]),
                "expected_total_bytes": wiktionary["expected_total_bytes"],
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
                "state": toolchain["truth_status"],
                "manifest_sha256": toolchain["manifest_sha256"],
                "source_commits": {row["name"]: row["commit_oid"] for row in toolchain["sources"]},
                "runtime": toolchain["runtime"]["required_python_series"],
                "wheel_lock_status": toolchain["wheel_lock"]["status"],
                "wheel_count": len(toolchain["wheel_lock"]["transitive_wheels"]),
                "debt_codes": [row["code"] for row in toolchain["debts"]],
                "execution_eligible": False,
            },
        },
    }
    result["status_sha256"] = hashlib.sha256(canonical_json(result).encode("utf-8")).hexdigest()
    return result
