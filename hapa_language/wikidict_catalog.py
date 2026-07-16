"""Exact, dependency-free contract for the pinned WikiDict seed catalog.

The catalog describes Git objects, not acquired corpus bytes.  Git blob OIDs
are deliberately kept distinct from the SHA-256 digests created by the later
dataset custody/import flow.  WikiDict pair rows are interwiki-title
observations; they never assert lexical equivalence or lexical absence.
"""

from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Dict, List, Mapping, Sequence

from .contracts import (
    SEMVER_RE,
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_string,
    validate_extensions,
)


CATALOG_SCHEMA_VERSION = "hapa.language.wikidict-source-catalog.v1"
TREE_ENUMERATION_SCHEMA_VERSION = "hapa.language.wikidict-tree-enumeration-fixture.v1"
CORE_LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
REPOSITORY_IDS = (
    "wikidict-it",
    "wikidict-en",
    "wikidict-ja",
    "wikidict-zh",
    "wikidict-wordlist",
)
GIT_OID_RE = re.compile(r"^[0-9a-f]{40}$")
TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$"
)

TRUTH_BOUNDARY = "interwiki_title_alignment_not_lexical_equivalence"
COVERAGE_TRUTH = "missing_artifact_is_not_lexical_absence"

# These values are deliberately executable contract data rather than examples.
# A syntactically valid 40-character OID is not enough: this seed catalog has a
# fixed evidence identity, and any ref/path/blob drift must require a new
# catalog version instead of silently changing what version 1.0.0 means.
PINNED_REPOSITORY_EVIDENCE = {
    "wikidict-it": {
        "url": "https://github.com/calderwong/wikidict-it",
        "role": "declared_fork",
        "upstream_url": "https://github.com/open-dict-data/wikidict-it",
        "target_language": "it",
        "artifact_kind": "directed_title_alignment",
        "commit_oid": "fc2d8fdece6efdc33e51a1251dc90b6289779f08",
        "tree_oid": "0e890fe7575ed195470ab851f06a7ed1dfcbaef8",
        "tree_entry_count": 117,
        "commit_timestamp": "2016-06-16T21:39:49-07:00",
        "license_blob_oid": "0b9f6828a7ddaa952826fbbbc4ebb4c14ea59641",
        "readme_blob_oid": "ee65a5b665557d9b950f413e53ce85ed16536039",
    },
    "wikidict-en": {
        "url": "https://github.com/open-dict-data/wikidict-en",
        "role": "upstream",
        "upstream_url": None,
        "target_language": "en",
        "artifact_kind": "directed_title_alignment",
        "commit_oid": "cd76d5334638144046a819c76076a003436a597a",
        "tree_oid": "04d110d59882948230f7482fd5eee43872f7acc8",
        "tree_entry_count": 117,
        "commit_timestamp": "2016-06-16T20:30:10-07:00",
        "license_blob_oid": "0b9f6828a7ddaa952826fbbbc4ebb4c14ea59641",
        "readme_blob_oid": "5bf48af58d6e1d6eab56124f81847c0519869ace",
    },
    "wikidict-ja": {
        "url": "https://github.com/open-dict-data/wikidict-ja",
        "role": "upstream",
        "upstream_url": None,
        "target_language": "ja",
        "artifact_kind": "directed_title_alignment",
        "commit_oid": "e3f84169df111ca9e62f9f50e58077c301808944",
        "tree_oid": "ac7e1010b365588f5a819a918809a6e051c1926e",
        "tree_entry_count": 117,
        "commit_timestamp": "2016-06-16T17:59:12-07:00",
        "license_blob_oid": "0b9f6828a7ddaa952826fbbbc4ebb4c14ea59641",
        "readme_blob_oid": "df93a237a974084cbd3ff0a2346109a298fe3cb3",
    },
    "wikidict-zh": {
        "url": "https://github.com/calderwong/wikidict-zh",
        "role": "declared_fork",
        "upstream_url": "https://github.com/open-dict-data/wikidict-zh",
        "target_language": "zh",
        "artifact_kind": "directed_title_alignment",
        "commit_oid": "3486e42bf3c573f0ff658009764138fcca3f4f83",
        "tree_oid": "7a780126036d18ec6f03b1d65dce2fd187077620",
        "tree_entry_count": 117,
        "commit_timestamp": "2016-06-16T11:54:51-07:00",
        "license_blob_oid": "0b9f6828a7ddaa952826fbbbc4ebb4c14ea59641",
        "readme_blob_oid": "2cc08aaa38701fb65514496393d64d3d527be7a3",
    },
    "wikidict-wordlist": {
        "url": "https://github.com/open-dict-data/wikidict-wordlist",
        "role": "upstream",
        "upstream_url": None,
        "target_language": None,
        "artifact_kind": "monolingual_title_wordlist",
        "commit_oid": "b6f54ce4cb8443df623f3866cde2e58ddb0a5335",
        "tree_oid": "c9bc95c78816d7146052e45a59cc70b9992bdf79",
        "tree_entry_count": 119,
        "commit_timestamp": "2016-06-17T18:47:58-07:00",
        "license_blob_oid": "0b9f6828a7ddaa952826fbbbc4ebb4c14ea59641",
        "readme_blob_oid": "4bf97abd80820f0aee3d88297f712298d6d2c329",
    },
}

PINNED_ARTIFACT_BLOB_OIDS = {
    "artifact:wikidict:pair:en-it": "529ff61372ef01606193cc4c0f42307a1d4d1ba3",
    "artifact:wikidict:pair:ja-it": "c1c499873f7354a1b8d5557b859624dacb4d85b0",
    "artifact:wikidict:pair:zh-it": "0b4a0571181ef4c0498c7ee1b4f3f0072e0f82b7",
    "artifact:wikidict:pair:vi-it": "3bb63bd415a9e29116e9c8e1ea98160a5a953f4a",
    "artifact:wikidict:pair:ko-it": "ec0c8e9fdc02404f6d2bb52d2aa4112a6feafed9",
    "artifact:wikidict:pair:it-en": "d2a1e2706f70751167cd652d95fe449201cc8195",
    "artifact:wikidict:pair:ja-en": "4604634b092ea0bd8df7aed9c76e51022a748ede",
    "artifact:wikidict:pair:zh-en": "7fc4438edf016473431b48800eaba63850975b1d",
    "artifact:wikidict:pair:vi-en": "bc0c8d41a1a3e20c58133037b8854da77917e10f",
    "artifact:wikidict:pair:ko-en": "ae024d61f4d4eef15e5868de518e8e7bee4ac31d",
    "artifact:wikidict:pair:en-ja": "38058c595e86de419cb0076455db7b207f91adf4",
    "artifact:wikidict:pair:it-ja": "38d58aeabf63b5863bd559d7a042e0623c12e2cb",
    "artifact:wikidict:pair:zh-ja": "1745cf098beb30ef131a693eb8ba00e174bc11af",
    "artifact:wikidict:pair:vi-ja": "c47b28cbd8eed32ca492f8d7c77d1eb5a15cb6ca",
    "artifact:wikidict:pair:ko-ja": "69af0beac8d41599af0f7e014cd573616e8bcd4b",
    "artifact:wikidict:pair:en-zh": "ba80b6e10301a44c07776f640dab7002068bd26e",
    "artifact:wikidict:pair:it-zh": "a25b57ea5fb22b20a4b9b038af97b26d4a3693f1",
    "artifact:wikidict:pair:ja-zh": "6e0d465e8244396ec37d6fcf4f4286e5bd3b2b94",
    "artifact:wikidict:pair:vi-zh": "f3fca0a4ece990b617c899877aa0f6f7c01e6f13",
    "artifact:wikidict:pair:ko-zh": "b107fe7f97af1df55f4c90d53ae2eeb0d62b685f",
    "artifact:wikidict:wordlist:en:00": "6f811565217f883436f9e2a261d9f38d323a79f2",
    "artifact:wikidict:wordlist:en:01": "ddba68d8d9933e25450374f8df80656ef0becf73",
    "artifact:wikidict:wordlist:it": "acc688295beea78df62ffa5d2a99f0d6d38fc47c",
    "artifact:wikidict:wordlist:ja": "18703f2a1eddfee5804463788671978d85e88465",
    "artifact:wikidict:wordlist:zh": "67a7e1de5e2ef79a2d7a34f4d9fd56bf361fe60f",
    "artifact:wikidict:wordlist:vi": "bda9ba992b7ffa87da966e417ed2ab1fd85b631c",
    "artifact:wikidict:wordlist:ko": "e84f235a68e394ebb4445afb7e9dffcc85fdc9c0",
}


def _exact_object(value: Any, fields: Sequence[str], path: str) -> Mapping[str, Any]:
    item = require_mapping(value, path)
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    return item


def _const(value: Any, expected: Any, path: str) -> Any:
    if value != expected:
        fail("const", path, "must equal %r" % (expected,))
    return value


def _git_oid(value: Any, path: str) -> str:
    oid = require_string(value, path)
    if not GIT_OID_RE.fullmatch(oid):
        fail("git_oid", path, "must be a full lowercase 40-character Git object ID")
    return oid


def _nullable_git_oid(value: Any, path: str) -> None:
    if value is not None:
        fail("git_oid", path, "must be null when no repository exists")
    return None


def _nullable_string(value: Any, path: str) -> Any:
    if value is None:
        return None
    return require_string(value, path)


def _language(value: Any, path: str) -> str:
    language = require_string(value, path)
    if language not in CORE_LANGUAGES:
        fail("language", path, "must be one of the six catalog languages")
    return language


def _positive_integer(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        fail("range", path, "must be a positive integer")
    return value


def _safe_git_path(value: Any, path: str) -> str:
    git_path = require_string(value, path)
    parts = git_path.split("/")
    if (
        git_path.startswith("/")
        or "\\" in git_path
        or any(part in {"", ".", ".."} for part in parts)
    ):
        fail("git_path", path, "must be a repository-relative normalized Git path")
    return git_path


def _git_tree_oid(entries: Sequence[Mapping[str, Any]], path: str) -> str:
    """Rebuild the exact Git SHA-1 tree object from recursive blob rows."""

    root: Dict[str, Any] = {}
    for index, entry in enumerate(entries):
        entry_path = "%s[%d].git_path" % (path, index)
        parts = str(entry["git_path"]).split("/")
        node = root
        for component in parts[:-1]:
            existing = node.get(component)
            if existing is None:
                existing = {}
                node[component] = existing
            if not isinstance(existing, dict):
                fail("tree_path", entry_path, "conflicts with a blob path")
            node = existing
        leaf = parts[-1]
        if leaf in node:
            fail("tree_duplicate", entry_path, "conflicts with another tree entry")
        node[leaf] = (str(entry["mode"]), str(entry["git_blob_oid"]))

    def digest_tree(node: Mapping[str, Any]) -> str:
        serialized = []
        for name, value in node.items():
            name_bytes = name.encode("utf-8")
            if isinstance(value, dict):
                mode = "40000"
                oid = digest_tree(value)
                sort_key = name_bytes + b"/"
            else:
                mode, oid = value
                sort_key = name_bytes + b"\0"
            serialized.append(
                (
                    sort_key,
                    mode.encode("ascii")
                    + b" "
                    + name_bytes
                    + b"\0"
                    + bytes.fromhex(oid),
                )
            )
        payload = b"".join(value for _key, value in sorted(serialized))
        header = b"tree " + str(len(payload)).encode("ascii") + b"\0"
        return hashlib.sha1(header + payload).hexdigest()

    return digest_tree(root)


def _validate_generated_from(value: Any, path: str) -> Dict[str, Any]:
    fields = ("method", "observed_at", "core_languages", "truth_boundary")
    item = _exact_object(value, fields, path)
    observed_at = require_string(item["observed_at"], f"{path}.observed_at")
    if not TIMESTAMP_RE.fullmatch(observed_at):
        fail("timestamp", f"{path}.observed_at", "must be an offset-aware second-precision timestamp")
    languages = require_list(item["core_languages"], f"{path}.core_languages")
    normalized_languages = [
        _language(language, f"{path}.core_languages[{index}]")
        for index, language in enumerate(languages)
    ]
    if tuple(normalized_languages) != CORE_LANGUAGES:
        fail("core_languages", f"{path}.core_languages", "must use the canonical six-language order")
    return {
        "method": _const(item["method"], "pinned_git_tree_enumeration", f"{path}.method"),
        "observed_at": observed_at,
        "core_languages": normalized_languages,
        "truth_boundary": _const(item["truth_boundary"], TRUTH_BOUNDARY, f"{path}.truth_boundary"),
    }


def _validate_license_policy(value: Any, path: str) -> Dict[str, Any]:
    fields = ("spdx_id", "scope", "wikidata_licensing_url", "evidence_rule")
    item = _exact_object(value, fields, path)
    return {
        "spdx_id": _const(item["spdx_id"], "CC0-1.0", f"{path}.spdx_id"),
        "scope": _const(
            item["scope"],
            "exact_pinned_structured_data_artifacts",
            f"{path}.scope",
        ),
        "wikidata_licensing_url": _const(
            item["wikidata_licensing_url"],
            "https://www.wikidata.org/wiki/Wikidata:Licensing",
            f"{path}.wikidata_licensing_url",
        ),
        "evidence_rule": _const(
            item["evidence_rule"],
            "exact_repository_commit_tree_and_license_blob",
            f"{path}.evidence_rule",
        ),
    }


def _validate_repository_evidence(value: Any, path: str, *, license_record: bool) -> Dict[str, Any]:
    fields = ("path", "git_blob_oid", "evidence_status")
    item = _exact_object(value, fields, path)
    expected_path = "LICENSE" if license_record else "README.md"
    expected_status = (
        "exact_pinned_blob"
        if license_record
        else "descriptive_not_authoritative_file_inventory"
    )
    return {
        "path": _const(item["path"], expected_path, f"{path}.path"),
        "git_blob_oid": _git_oid(item["git_blob_oid"], f"{path}.git_blob_oid"),
        "evidence_status": _const(
            item["evidence_status"], expected_status, f"{path}.evidence_status"
        ),
    }


def _validate_repository(value: Any, path: str) -> Dict[str, Any]:
    fields = (
        "repository_id",
        "url",
        "role",
        "upstream_url",
        "target_language",
        "artifact_kind",
        "commit_oid",
        "tree_oid",
        "tree_entry_count",
        "commit_timestamp",
        "extraction_date",
        "extraction_date_status",
        "license",
        "readme",
        "freshness_status",
    )
    item = _exact_object(value, fields, path)
    repository_id = require_string(item["repository_id"], f"{path}.repository_id")
    if repository_id not in REPOSITORY_IDS:
        fail("repository_id", f"{path}.repository_id", "is outside the pinned catalog")
    url = require_string(item["url"], f"{path}.url")
    if not url.startswith("https://github.com/") or url.endswith("/tree/main"):
        fail("repository_url", f"{path}.url", "must identify the repository, not a moving branch")
    role = require_string(item["role"], f"{path}.role")
    if role not in {"declared_fork", "upstream"}:
        fail("repository_role", f"{path}.role", "must be declared_fork or upstream")
    upstream_url = _nullable_string(item["upstream_url"], f"{path}.upstream_url")
    if role == "declared_fork" and (upstream_url is None or upstream_url == url):
        fail("fork_role", f"{path}.upstream_url", "a declared fork must name its distinct upstream")
    if role == "upstream" and upstream_url is not None:
        fail("fork_role", f"{path}.upstream_url", "an upstream repository must not name another upstream")

    target_language = item["target_language"]
    artifact_kind = require_string(item["artifact_kind"], f"{path}.artifact_kind")
    if repository_id == "wikidict-wordlist":
        _const(target_language, None, f"{path}.target_language")
        _const(artifact_kind, "monolingual_title_wordlist", f"{path}.artifact_kind")
    else:
        target_language = _language(target_language, f"{path}.target_language")
        _const(artifact_kind, "directed_title_alignment", f"{path}.artifact_kind")

    timestamp = require_string(item["commit_timestamp"], f"{path}.commit_timestamp")
    if not TIMESTAMP_RE.fullmatch(timestamp):
        fail("timestamp", f"{path}.commit_timestamp", "must preserve the Git commit timestamp")
    _const(item["extraction_date"], None, f"{path}.extraction_date")
    _const(item["extraction_date_status"], "unknown", f"{path}.extraction_date_status")
    normalized = {
        "repository_id": repository_id,
        "url": url,
        "role": role,
        "upstream_url": upstream_url,
        "target_language": target_language,
        "artifact_kind": artifact_kind,
        "commit_oid": _git_oid(item["commit_oid"], f"{path}.commit_oid"),
        "tree_oid": _git_oid(item["tree_oid"], f"{path}.tree_oid"),
        "tree_entry_count": _positive_integer(item["tree_entry_count"], f"{path}.tree_entry_count"),
        "commit_timestamp": timestamp,
        "extraction_date": None,
        "extraction_date_status": "unknown",
        "license": _validate_repository_evidence(item["license"], f"{path}.license", license_record=True),
        "readme": _validate_repository_evidence(item["readme"], f"{path}.readme", license_record=False),
        "freshness_status": _const(
            item["freshness_status"], "historical_snapshot", f"{path}.freshness_status"
        ),
    }
    expected = PINNED_REPOSITORY_EVIDENCE[repository_id]
    for field in (
        "url",
        "role",
        "upstream_url",
        "target_language",
        "artifact_kind",
        "commit_oid",
        "tree_oid",
        "tree_entry_count",
        "commit_timestamp",
    ):
        _const(normalized[field], expected[field], f"{path}.{field}")
    _const(
        normalized["license"]["git_blob_oid"],
        expected["license_blob_oid"],
        f"{path}.license.git_blob_oid",
    )
    _const(
        normalized["readme"]["git_blob_oid"],
        expected["readme_blob_oid"],
        f"{path}.readme.git_blob_oid",
    )
    return normalized


def _validate_target_gap(value: Any, path: str) -> Dict[str, Any]:
    fields = (
        "target_language",
        "status",
        "repository_url",
        "commit_oid",
        "tree_oid",
        "reason",
    )
    item = _exact_object(value, fields, path)
    target = _language(item["target_language"], f"{path}.target_language")
    if target not in {"vi", "ko"}:
        fail("target_repository_gap", f"{path}.target_language", "only Vietnamese and Korean are absent targets")
    _const(item["repository_url"], None, f"{path}.repository_url")
    _nullable_git_oid(item["commit_oid"], f"{path}.commit_oid")
    _nullable_git_oid(item["tree_oid"], f"{path}.tree_oid")
    return {
        "target_language": target,
        "status": _const(
            item["status"], "not_available_in_pinned_catalog", f"{path}.status"
        ),
        "repository_url": None,
        "commit_oid": None,
        "tree_oid": None,
        "reason": _const(
            item["reason"],
            "no_target_repository_identified_do_not_invent",
            f"{path}.reason",
        ),
    }


def _validate_artifact(value: Any, path: str, repositories: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    fields = (
        "artifact_id",
        "repository_id",
        "git_path",
        "git_blob_oid",
        "artifact_kind",
        "source_language",
        "target_language",
        "language",
        "segment",
        "semantic_status",
    )
    item = _exact_object(value, fields, path)
    artifact_id = require_string(item["artifact_id"], f"{path}.artifact_id")
    repository_id = require_string(item["repository_id"], f"{path}.repository_id")
    if repository_id not in repositories:
        fail("repository_closure", f"{path}.repository_id", "must reference a catalog repository")
    artifact_kind = require_string(item["artifact_kind"], f"{path}.artifact_kind")
    source_language = item["source_language"]
    target_language = item["target_language"]
    language = item["language"]
    segment = _nullable_string(item["segment"], f"{path}.segment")
    repository = repositories[repository_id]
    if artifact_kind == "directed_title_alignment":
        source_language = _language(source_language, f"{path}.source_language")
        target_language = _language(target_language, f"{path}.target_language")
        if source_language == target_language:
            fail("directed_pair", path, "source and target languages must differ")
        _const(language, None, f"{path}.language")
        _const(segment, None, f"{path}.segment")
        if repository["artifact_kind"] != artifact_kind or repository["target_language"] != target_language:
            fail("repository_closure", path, "the pair must use its exact target repository")
        semantic_status = _const(
            item["semantic_status"],
            "interwiki_title_alignment_only",
            f"{path}.semantic_status",
        )
    elif artifact_kind == "monolingual_title_wordlist":
        _const(source_language, None, f"{path}.source_language")
        _const(target_language, None, f"{path}.target_language")
        language = _language(language, f"{path}.language")
        if repository_id != "wikidict-wordlist":
            fail("repository_closure", f"{path}.repository_id", "wordlists must use the wordlist repository")
        if language != "en" and segment is not None:
            fail("wordlist_segment", f"{path}.segment", "only the split English wordlist has segment labels")
        if language == "en" and segment not in {"00", "01"}:
            fail("wordlist_segment", f"{path}.segment", "English requires the exact 00/01 split")
        semantic_status = _const(
            item["semantic_status"],
            "monolingual_title_membership_only",
            f"{path}.semantic_status",
        )
    else:
        fail("artifact_kind", f"{path}.artifact_kind", "has an unsupported catalog artifact kind")
    normalized = {
        "artifact_id": artifact_id,
        "repository_id": repository_id,
        "git_path": _safe_git_path(item["git_path"], f"{path}.git_path"),
        "git_blob_oid": _git_oid(item["git_blob_oid"], f"{path}.git_blob_oid"),
        "artifact_kind": artifact_kind,
        "source_language": source_language,
        "target_language": target_language,
        "language": language,
        "segment": segment,
        "semantic_status": semantic_status,
    }
    if artifact_id not in PINNED_ARTIFACT_BLOB_OIDS:
        fail("artifact_inventory", f"{path}.artifact_id", "is outside the exact pinned artifact inventory")
    _const(
        normalized["git_blob_oid"],
        PINNED_ARTIFACT_BLOB_OIDS[artifact_id],
        f"{path}.git_blob_oid",
    )
    if artifact_kind == "directed_title_alignment":
        expected_id = "artifact:wikidict:pair:%s-%s" % (source_language, target_language)
        expected_repository = "wikidict-%s" % target_language
        expected_path = "data/%s-%s_wiki.txt" % (source_language, target_language)
    else:
        suffix = ":%s" % segment if segment is not None else ""
        expected_id = "artifact:wikidict:wordlist:%s%s" % (language, suffix)
        expected_repository = "wikidict-wordlist"
        if segment is None:
            expected_path = "data/%s-wordlist_wiki.txt" % language
        else:
            expected_path = "data/%s-wordlist_wiki-%s.txt" % (language, segment)
    _const(artifact_id, expected_id, f"{path}.artifact_id")
    _const(repository_id, expected_repository, f"{path}.repository_id")
    _const(normalized["git_path"], expected_path, f"{path}.git_path")
    return normalized


def _project_coverage(artifacts: Sequence[Mapping[str, Any]], gaps: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    directed = {
        (artifact["source_language"], artifact["target_language"]): artifact["artifact_id"]
        for artifact in artifacts
        if artifact["artifact_kind"] == "directed_title_alignment"
    }
    gap_targets = {gap["target_language"] for gap in gaps}
    directions: List[Dict[str, Any]] = []
    for source in CORE_LANGUAGES:
        for target in CORE_LANGUAGES:
            if source == target:
                continue
            artifact_id = directed.get((source, target))
            if artifact_id is not None:
                status = "available"
            elif target in gap_targets:
                status = "target_repository_unavailable"
            else:
                status = "artifact_unavailable"
            directions.append(
                {
                    "source_language": source,
                    "target_language": target,
                    "status": status,
                    "artifact_id": artifact_id,
                }
            )
    wordlists = []
    for language in CORE_LANGUAGES:
        artifact_ids = [
            artifact["artifact_id"]
            for artifact in artifacts
            if artifact["artifact_kind"] == "monolingual_title_wordlist"
            and artifact["language"] == language
        ]
        wordlists.append(
            {"language": language, "status": "available" if artifact_ids else "unavailable", "artifact_ids": artifact_ids}
        )
    available = sum(direction["status"] == "available" for direction in directions)
    return {
        "ordered_direction_count": len(directions),
        "available_direction_count": available,
        "unavailable_direction_count": len(directions) - available,
        "directions": directions,
        "missing_vietnamese_korean_directions": [
            {"source_language": "vi", "target_language": "ko"},
            {"source_language": "ko", "target_language": "vi"},
        ],
        "wordlists": wordlists,
        "coverage_truth": COVERAGE_TRUTH,
    }


def project_wikidict_coverage(value: Any, path: str = "$") -> Dict[str, Any]:
    """Project the deterministic ordered six-language matrix from catalog rows."""

    item = require_mapping(value, path)
    repositories_raw = require_list(item.get("repositories"), f"{path}.repositories")
    repositories_list = [
        _validate_repository(repository, f"{path}.repositories[{index}]")
        for index, repository in enumerate(repositories_raw)
    ]
    repositories = {repository["repository_id"]: repository for repository in repositories_list}
    gaps = [
        _validate_target_gap(gap, f"{path}.target_repository_gaps[{index}]")
        for index, gap in enumerate(require_list(item.get("target_repository_gaps"), f"{path}.target_repository_gaps"))
    ]
    artifacts = [
        _validate_artifact(artifact, f"{path}.artifacts[{index}]", repositories)
        for index, artifact in enumerate(require_list(item.get("artifacts"), f"{path}.artifacts"))
    ]
    return _project_coverage(artifacts, gaps)


def _validate_staleness(value: Any, path: str) -> Dict[str, Any]:
    fields = (
        "status",
        "extraction_date",
        "extraction_date_status",
        "basis",
        "current_use",
        "current_refresh_required",
    )
    item = _exact_object(value, fields, path)
    expected_basis = [
        "repository_commit_timestamps_are_2016_metadata_only",
        "source_dump_and_extraction_metadata_are_absent",
    ]
    return {
        "status": _const(
            item["status"],
            "historical_snapshot_stale_for_current_coverage",
            f"{path}.status",
        ),
        "extraction_date": _const(item["extraction_date"], None, f"{path}.extraction_date"),
        "extraction_date_status": _const(
            item["extraction_date_status"], "unknown", f"{path}.extraction_date_status"
        ),
        "basis": _const(item["basis"], expected_basis, f"{path}.basis"),
        "current_use": _const(
            item["current_use"], "bootstrap_and_regression_baseline_only", f"{path}.current_use"
        ),
        "current_refresh_required": _const(
            item["current_refresh_required"], True, f"{path}.current_refresh_required"
        ),
    }


def validate_wikidict_source_catalog(value: Any, path: str = "$") -> Dict[str, Any]:
    """Validate the closed catalog and its derived coverage without mutation."""

    fields = (
        "schema_version",
        "catalog_id",
        "version",
        "generated_from",
        "license_policy",
        "repositories",
        "target_repository_gaps",
        "artifacts",
        "coverage",
        "staleness",
        "extensions",
    )
    item = _exact_object(value, fields, path)
    version = require_string(item["version"], f"{path}.version")
    if not SEMVER_RE.fullmatch(version):
        fail("semver", f"{path}.version", "must be semantic version syntax")

    repositories_list = [
        _validate_repository(repository, f"{path}.repositories[{index}]")
        for index, repository in enumerate(require_list(item["repositories"], f"{path}.repositories"))
    ]
    repository_ids = [repository["repository_id"] for repository in repositories_list]
    if tuple(repository_ids) != REPOSITORY_IDS:
        fail("repository_inventory", f"{path}.repositories", "must use the exact pinned repository order")
    repositories = {repository["repository_id"]: repository for repository in repositories_list}

    gaps = [
        _validate_target_gap(gap, f"{path}.target_repository_gaps[{index}]")
        for index, gap in enumerate(require_list(item["target_repository_gaps"], f"{path}.target_repository_gaps"))
    ]
    if [gap["target_language"] for gap in gaps] != ["vi", "ko"]:
        fail("target_repository_gap", f"{path}.target_repository_gaps", "must explicitly record Vietnamese then Korean")

    artifacts = [
        _validate_artifact(artifact, f"{path}.artifacts[{index}]", repositories)
        for index, artifact in enumerate(require_list(item["artifacts"], f"{path}.artifacts"))
    ]
    artifact_ids = [artifact["artifact_id"] for artifact in artifacts]
    artifact_paths = [(artifact["repository_id"], artifact["git_path"]) for artifact in artifacts]
    if len(artifact_ids) != len(set(artifact_ids)):
        fail("artifact_unique", f"{path}.artifacts", "must not repeat artifact IDs")
    if len(artifact_paths) != len(set(artifact_paths)):
        fail("artifact_unique", f"{path}.artifacts", "must not repeat repository paths")
    if len(artifacts) != 27:
        fail("artifact_inventory", f"{path}.artifacts", "must contain 20 pair blobs and 7 wordlist blobs")
    if tuple(artifact_ids) != tuple(PINNED_ARTIFACT_BLOB_OIDS):
        fail("artifact_inventory", f"{path}.artifacts", "must use the exact pinned artifact order")

    projected = _project_coverage(artifacts, gaps)
    coverage = copy.deepcopy(dict(require_mapping(item["coverage"], f"{path}.coverage")))
    if coverage != projected:
        fail("coverage_projection", f"{path}.coverage", "must equal the deterministic catalog projection")
    if projected["available_direction_count"] != 20 or projected["unavailable_direction_count"] != 10:
        fail("coverage_inventory", f"{path}.coverage", "must expose exactly 20 available and 10 unavailable directions")
    if any(wordlist["status"] != "available" for wordlist in projected["wordlists"]):
        fail("wordlist_inventory", f"{path}.coverage.wordlists", "all six core languages require wordlists")

    return {
        "schema_version": _const(item["schema_version"], CATALOG_SCHEMA_VERSION, f"{path}.schema_version"),
        "catalog_id": require_string(item["catalog_id"], f"{path}.catalog_id"),
        "version": version,
        "generated_from": _validate_generated_from(item["generated_from"], f"{path}.generated_from"),
        "license_policy": _validate_license_policy(item["license_policy"], f"{path}.license_policy"),
        "repositories": repositories_list,
        "target_repository_gaps": gaps,
        "artifacts": artifacts,
        "coverage": projected,
        "staleness": _validate_staleness(item["staleness"], f"{path}.staleness"),
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def validate_wikidict_tree_enumeration(catalog: Any, value: Any, path: str = "$") -> Dict[str, Any]:
    """Prove catalog paths/OIDs came from complete pinned ``git ls-tree`` rows."""

    normalized_catalog = validate_wikidict_source_catalog(catalog, "$.catalog")
    fields = ("schema_version", "truth_status", "repositories")
    item = _exact_object(value, fields, path)
    repository_rows = require_list(item["repositories"], f"{path}.repositories")
    if len(repository_rows) != len(normalized_catalog["repositories"]):
        fail("tree_inventory", f"{path}.repositories", "must enumerate every pinned repository")

    normalized_rows = []
    catalog_repositories = {
        repository["repository_id"]: repository
        for repository in normalized_catalog["repositories"]
    }
    for index, row in enumerate(repository_rows):
        row_path = f"{path}.repositories[{index}]"
        repository = _exact_object(
            row,
            ("repository_id", "commit_oid", "tree_oid", "entries"),
            row_path,
        )
        repository_id = require_string(repository["repository_id"], f"{row_path}.repository_id")
        if repository_id not in catalog_repositories:
            fail("repository_closure", f"{row_path}.repository_id", "must reference a pinned repository")
        catalog_repository = catalog_repositories[repository_id]
        commit_oid = _git_oid(repository["commit_oid"], f"{row_path}.commit_oid")
        tree_oid = _git_oid(repository["tree_oid"], f"{row_path}.tree_oid")
        if commit_oid != catalog_repository["commit_oid"] or tree_oid != catalog_repository["tree_oid"]:
            fail("immutable_ref", row_path, "must enumerate the exact pinned commit and tree")
        entries = []
        entry_keys = set()
        for entry_index, raw_entry in enumerate(require_list(repository["entries"], f"{row_path}.entries")):
            entry_path = f"{row_path}.entries[{entry_index}]"
            entry = _exact_object(
                raw_entry,
                ("mode", "object_type", "git_blob_oid", "git_path"),
                entry_path,
            )
            normalized_entry = {
                "mode": _const(entry["mode"], "100644", f"{entry_path}.mode"),
                "object_type": _const(entry["object_type"], "blob", f"{entry_path}.object_type"),
                "git_blob_oid": _git_oid(entry["git_blob_oid"], f"{entry_path}.git_blob_oid"),
                "git_path": _safe_git_path(entry["git_path"], f"{entry_path}.git_path"),
            }
            if normalized_entry["git_path"] in entry_keys:
                fail("tree_duplicate", f"{row_path}.entries", "must not repeat Git paths")
            entry_keys.add(normalized_entry["git_path"])
            entries.append(normalized_entry)
        if len(entries) != catalog_repository["tree_entry_count"]:
            fail("tree_inventory", f"{row_path}.entries", "must be the complete pinned recursive tree")
        computed_tree_oid = _git_tree_oid(entries, f"{row_path}.entries")
        if computed_tree_oid != tree_oid:
            fail(
                "tree_object_oid",
                f"{row_path}.entries",
                "does not reconstruct the declared pinned Git tree object",
            )
        by_path = {entry["git_path"]: entry["git_blob_oid"] for entry in entries}
        expected_entries = [
            catalog_repository["license"],
            catalog_repository["readme"],
        ] + [
            {"path": artifact["git_path"], "git_blob_oid": artifact["git_blob_oid"]}
            for artifact in normalized_catalog["artifacts"]
            if artifact["repository_id"] == repository_id
        ]
        for expected in expected_entries:
            expected_path = expected["path"]
            if expected_path not in by_path:
                fail("tree_path", f"{row_path}.entries", "is missing catalog path %s" % expected_path)
            if by_path[expected_path] != expected["git_blob_oid"]:
                fail("tree_blob_oid", f"{row_path}.entries", "has the wrong Git blob OID for %s" % expected_path)
        normalized_rows.append(
            {
                "repository_id": repository_id,
                "commit_oid": commit_oid,
                "tree_oid": tree_oid,
                "entries": entries,
            }
        )
    if [row["repository_id"] for row in normalized_rows] != list(REPOSITORY_IDS):
        fail("tree_inventory", f"{path}.repositories", "must use the catalog repository order")
    return {
        "schema_version": _const(
            item["schema_version"], TREE_ENUMERATION_SCHEMA_VERSION, f"{path}.schema_version"
        ),
        "truth_status": _const(
            item["truth_status"],
            "exact_git_tree_metadata_not_acquired_file_sha256",
            f"{path}.truth_status",
        ),
        "repositories": normalized_rows,
    }
