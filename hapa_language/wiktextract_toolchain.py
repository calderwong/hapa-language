"""Pure verification helpers for the retained Wiktextract toolchain.

This module never installs, extracts, downloads, or mutates application state.
It validates checkout custody and canonicalizes already-produced JSON Lines
while preserving edition-specific schemas.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .events import canonical_json


CORE_EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
TOOLCHAIN_INVENTORY_SCHEMA = "hapa.language.wiktextract-artifact-inventory.v1"
SUPERVISION_RECEIPT_SCHEMA = "hapa.language.wiktextract-supervision-receipt.v3"
SHA256_LENGTH = 64
EXPECTED_RUNTIME_PYTHON_SHA256 = (
    "1699bf8aa705a8bb71613bef5cdd7d7c8c9d9a188a841f41679aa9b5830b8f60"
)
EXPECTED_SANDBOX_PROFILE_SHA256 = (
    "490435d01602eb2ee0e96a8dc59eb55c9378832c67f3b926d8dc96e50bcdae24"
)
EXPECTED_HARNESS_SHA256 = (
    "3086b4fc8342b3594a60bc93d949b0eae61b11e8ffdba67c1adde38163d6d3d9"
)
EXPECTED_SUPERVISOR_SHA256 = (
    "1694e2bfb4401efc3266518fbec4d0a301e1b07e39bd80cf869aacdab70e3fdc"
)
EXPECTED_LAUNCHER_SHA256 = (
    "fb710dd872718aff529344305543b41695ead3435b52c87ca48f9e41836e371c"
)
EXPECTED_ENVIRONMENT_SHA256 = (
    "17bf813bb7e21d262c99b3fe5e6610b4bbeb22b8fc33b71378706b5357debe58"
)
SUPERVISION_LIMITS: Mapping[str, int] = {
    "process_tree_rss_bytes": 1_073_741_824,
    "aggregate_output_bytes": 67_108_864,
    "wall_deadline_seconds": 300,
    "cpu_seconds": 300,
    "per_file_bytes": 67_108_864,
    "open_files": 256,
    "poll_interval_ms": 50,
}
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
PARSER_ERRORS_OUTPUT: Mapping[str, Any] = {
    "role": "parser_errors",
    "filename": "{edition}-errors.json",
    "bytes": 77,
    "sha256": "a52f4fceb61f3b7041473da56caa4b78463b16ee3473391a510716877d57a280",
}
PAGE_RAW_OUTPUTS: Mapping[str, Mapping[str, Any]] = {
    "en": {"bytes": 531, "sha256": "dd14a756eb31d144d54990df166adc430ee7c932d56d60bd6605bf31e239d7c0"},
    "it": {"bytes": 320, "sha256": "1a545dfebde9d8433246abea2aac3a1e31c330a6dc4a529cc9540282193e855f"},
    "ja": {"bytes": 314, "sha256": "21abc658975816bc66c243c4ef52ae67d09d6c173f0a98612af9a5faf5b4b24b"},
    "zh": {"bytes": 220, "sha256": "8cac4227b5586fccf63de33d6032fc5fb136c254d8c34184258635b53ec2b925"},
    "vi": {"bytes": 279, "sha256": "62fb9be8076e428af23e6a6d0489d8024a63e627fa96e8dd791c26933ac83b17"},
    "ko": {"bytes": 216, "sha256": "4d57f3edac58306a5e7a5f62b584447139ac55f717ced7d4300f1a9e54240cfb"},
}
FULL_DUMP_RAW_OUTPUT: Mapping[str, Any] = {
    "bytes": 140,
    "sha256": "16cccf61427e7560a85427b3451c34c50ae42b7ae13dedbc79ea201d31d8a39a",
}
EXPECTED_RUNTIME_DISTRIBUTIONS: Tuple[Tuple[str, str], ...] = (
    ("annotated-types", "0.7.0"),
    ("certifi", "2026.6.17"),
    ("charset-normalizer", "3.4.9"),
    ("click", "8.4.2"),
    ("dateparser", "1.4.1"),
    ("defusedxml", "0.7.1"),
    ("idna", "3.18"),
    ("joblib", "1.5.3"),
    ("levenshtein", "0.27.3"),
    ("lupa", "2.8"),
    ("lxml", "6.1.1"),
    ("mediawiki-langcodes", "0.2.24"),
    ("nltk", "3.10.0"),
    ("psutil", "7.2.2"),
    ("pydantic", "2.13.4"),
    ("pydantic-core", "2.46.4"),
    ("python-dateutil", "2.9.0.post0"),
    ("pytz", "2026.2"),
    ("rapidfuzz", "3.14.5"),
    ("regex", "2026.7.10"),
    ("requests", "2.34.2"),
    ("six", "1.17.0"),
    ("tqdm", "4.68.4"),
    ("typing-extensions", "4.16.0"),
    ("typing-inspection", "0.4.2"),
    ("tzlocal", "5.4.4"),
    ("urllib3", "2.7.0"),
    ("wikitextprocessor", "0.4.96"),
    ("wiktextract", "1.99.7"),
)


def expected_sealed_environment() -> Dict[str, Any]:
    """Return the exact closed environment attested by the trusted launcher."""

    distributions = [
        {"name": name, "version": version}
        for name, version in EXPECTED_RUNTIME_DISTRIBUTIONS
    ]
    return {
        "schema_version": "hapa.language.sealed-wiktextract-environment.v1",
        "python_version": "3.12.11",
        "implementation": "CPython",
        "machine": "arm64",
        "soabi": "cpython-312-darwin",
        "sys_executable_layout": "<stage>/runtime/python/bin/python3.12",
        "sys_prefix_layout": "<stage>/runtime/python",
        "sys_base_prefix_layout": "<stage>/runtime/python",
        "sys_path_layout": [
            "<working-directory>",
            "<stage>/environment/site-packages",
            "<stage>/runtime/python/lib/python312.zip",
            "<stage>/runtime/python/lib/python3.12",
            "<stage>/runtime/python/lib/python3.12/lib-dynload",
        ],
        "site_packages_layout": "<stage>/environment/site-packages",
        "wheel_count": 29,
        "distributions": distributions,
        "distribution_inventory_sha256": (
            "ee001d46d0a2ca2a8f9a07a88df729c70b7e23d016b9cac4b48c8252a4db43d5"
        ),
        "staged_file_count": 4798,
        "staged_file_inventory_sha256": (
            "92352f482f7335d825324ac2738ca0d867612925c667b349b3e2a90113a95d4c"
        ),
        "wheel_data_layout_present": False,
        "native_layout_proven": True,
        "runtime_archive_symlinks_omitted": True,
        "no_follow_post_execution_verified": True,
    }


def exact_supervised_golden_outputs(
    edition: str, *, full_dump: bool = False
) -> List[Dict[str, Any]]:
    """Return the exact retained success outputs for one closed fixture path."""

    if edition not in CORE_EDITIONS or (full_dump and edition != "en"):
        _fail("wiktextract_fixture_binding", "fixture output binding is invalid")
    raw = FULL_DUMP_RAW_OUTPUT if full_dump else PAGE_RAW_OUTPUTS[edition]
    stdout = (
        {
            "bytes": 125,
            "sha256": "cf1948f4300c865d7ff41910c56ee002237ac1aaba042990bf36f2fa1c5da338",
        }
        if full_dump
        else {"bytes": 0, "sha256": EMPTY_SHA256}
    )
    return [
        {
            "role": "raw_jsonl",
            "filename": "%s.jsonl" % edition,
            "bytes": raw["bytes"],
            "sha256": raw["sha256"],
        },
        {
            **PARSER_ERRORS_OUTPUT,
            "filename": PARSER_ERRORS_OUTPUT["filename"].format(edition=edition),
        },
        {
            "role": "supervisor_stdout",
            "filename": "supervisor.stdout",
            "bytes": stdout["bytes"],
            "sha256": stdout["sha256"],
        },
        {
            "role": "supervisor_stderr",
            "filename": "supervisor.stderr",
            "bytes": 0,
            "sha256": EMPTY_SHA256,
        },
    ]
PAGE_FIXTURE_BINDINGS: Mapping[str, Mapping[str, Any]] = {
    "en": {
        "path": "fixtures/derived/en-water.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 341,
        "sha256": "270a147a9bf284b54e1fb9313e633b966d1cb168ae59dee64174b224076d4710",
    },
    "it": {
        "path": "fixtures/derived/it-acqua.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 298,
        "sha256": "3e11cafa2ffedb1567e6742c1a1325438bf8e00f8a57b8d83ae293e6e1966337",
    },
    "ja": {
        "path": "fixtures/derived/ja-water.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 255,
        "sha256": "92a9a65af28cb28b414efc28881e8c842ac194394695e7dab788c73ac439b42b",
    },
    "zh": {
        "path": "fixtures/derived/zh-water.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 176,
        "sha256": "9aeda2ac28cf9286651c870aba6c764bdd1626a3efc554e3c557f62d4bba548e",
    },
    "vi": {
        "path": "fixtures/derived/vi-water.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 248,
        "sha256": "4802025f2cf4eda6d2afdb7c0e5fcf481b770748ae7af51177064fd0b39370ee",
    },
    "ko": {
        "path": "fixtures/derived/ko-water.wikitext",
        "role": "derived_parser_fixture",
        "bytes": 147,
        "sha256": "a7f596e9fc6775a581dee56b5c2ea457d4d4aab6294c6a5e9b721e52b8d4e326",
    },
}
OVERRIDE_FIXTURE_BINDINGS: Mapping[str, Mapping[str, Any]] = {
    "it": {
        "path": "fixtures/derived/it-overrides.json",
        "role": "derived_parser_fixture",
        "bytes": 106,
        "sha256": "e0887a471d0bbd28592510f80910608999e2c784a8870031535df38791feac07",
    }
}
FULL_DUMP_FIXTURE_BINDING: Mapping[str, Any] = {
    "edition": "en",
    "path": "fixtures/adversarial/full-path-en.xml.bz2",
    "role": "adversarial_fixture",
    "bytes": 591,
    "sha256": "2bf142df7ffcb9541d4bcb05d9b71b124efa520ba29d70383698b258393ff730",
}
NLTK_WORDS_BINDING: Mapping[str, Any] = {
    "path": "nltk-data/corpora/words.zip",
    "role": "runtime_data",
    "bytes": 757_777,
    "sha256": "54ed02917d6771dcc3e8141218960d020947f7f2ccfd9ac9b320979349746015",
}


class WiktextractToolchainError(ValueError):
    """Typed, stable failure at the toolchain verification boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise WiktextractToolchainError(code, message)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonicalize_wiktextract_jsonl(
    raw: Union[str, bytes],
    edition: str,
    *,
    max_input_bytes: int = 67_108_864,
) -> Dict[str, Any]:
    """Canonicalize one bounded output while enforcing entry-language scope.

    Japanese at the retained upstream pin ignores ``--language-code``.  The
    same postcondition is therefore applied to every edition: a record is
    eligible only when its own ``lang_code`` exactly matches the edition.
    Rejected records are counted and hashed rather than silently discarded.
    Record order is preserved so an upstream ordering drift remains visible.
    """

    if edition not in CORE_EDITIONS:
        _fail("wiktextract_edition_unsupported", "edition is not in the core-six lock")
    encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
    if not isinstance(encoded, bytes):
        _fail("wiktextract_output_type", "raw output must be UTF-8 text or bytes")
    if len(encoded) > max_input_bytes:
        _fail("wiktextract_output_limit", "raw output exceeds the configured byte cap")
    try:
        text = encoded.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WiktextractToolchainError(
            "wiktextract_output_encoding", "raw output is not valid UTF-8"
        ) from exc

    eligible: List[Mapping[str, Any]] = []
    rejected_digests: List[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WiktextractToolchainError(
                "wiktextract_output_json",
                "raw output line %d is not valid JSON" % line_number,
            ) from exc
        if not isinstance(value, dict):
            _fail("wiktextract_output_record", "every JSON line must be an object")
        if not isinstance(value.get("word"), str) or not value["word"]:
            _fail("wiktextract_output_record", "every record must have a word")
        lang_code = value.get("lang_code")
        if not isinstance(lang_code, str) or not lang_code:
            _fail("wiktextract_output_record", "every record must have a lang_code")
        if lang_code != edition:
            rejected_digests.append(_sha256(canonical_json(value).encode("utf-8")))
            continue
        eligible.append(value)

    if not eligible:
        _fail(
            "wiktextract_output_no_eligible_records",
            "output contains no record whose lang_code matches the edition",
        )
    canonical_lines = [canonical_json(value) for value in eligible]
    canonical_bytes = ("\n".join(canonical_lines) + "\n").encode("utf-8")
    keysets = sorted({tuple(sorted(value)) for value in eligible})
    return {
        "edition": edition,
        "canonical_bytes": canonical_bytes,
        "canonical_sha256": _sha256(canonical_bytes),
        "eligible_record_count": len(eligible),
        "rejected_record_count": len(rejected_digests),
        "rejected_record_sha256": rejected_digests,
        "top_level_keysets": [list(keys) for keys in keysets],
    }


def _safe_relative_path(value: Any) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        _fail("wiktextract_inventory_path", "artifact path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        _fail("wiktextract_inventory_path", "artifact path escapes the toolchain root")
    return path


def inventory_digest(entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the canonical digest of the exact artifact rows."""

    return _sha256(canonical_json(list(entries)).encode("utf-8"))


def _stable_file_facts(value: os.stat_result) -> Tuple[int, ...]:
    return (
        int(value.st_dev),
        int(value.st_ino),
        int(value.st_mode),
        int(value.st_nlink),
        int(value.st_size),
        int(value.st_mtime_ns),
        int(value.st_ctime_ns),
    )


def _directory_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


def _file_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


def scan_no_follow_artifact_tree(
    root: Path, *, capture_paths: Sequence[str] = ()
) -> Dict[str, Any]:
    """Hash every descendant through no-follow descriptors.

    Directory and broken symlinks are rejected before recursion, and FIFOs,
    sockets, devices, and every other non-regular node fail closed.  The
    descriptor identity checks also prevent a path replacement from silently
    changing the object hashed after its ``lstat`` observation.
    """

    requested = Path(os.path.abspath(os.fspath(Path(root))))
    captures: Set[str] = set(capture_paths)
    for value in captures:
        _safe_relative_path(value)
    try:
        root_lstat = requested.lstat()
    except OSError as exc:
        raise WiktextractToolchainError(
            "wiktextract_inventory_root", "toolchain root is unavailable"
        ) from exc
    if stat.S_ISLNK(root_lstat.st_mode) or not stat.S_ISDIR(root_lstat.st_mode):
        _fail("wiktextract_inventory_root", "toolchain root is not a real directory")
    try:
        root_descriptor = os.open(str(requested), _directory_flags())
    except OSError as exc:
        raise WiktextractToolchainError(
            "wiktextract_inventory_root", "toolchain root cannot be opened safely"
        ) from exc

    files: Dict[str, Dict[str, Any]] = {}
    directories: Set[str] = set()
    captured: Dict[str, bytes] = {}

    def walk(directory_descriptor: int, prefix: PurePosixPath) -> None:
        try:
            with os.scandir(directory_descriptor) as iterator:
                children = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            raise WiktextractToolchainError(
                "wiktextract_inventory_scan", "toolchain directory cannot be scanned"
            ) from exc
        for child in children:
            relative = (
                PurePosixPath(child.name)
                if prefix == PurePosixPath(".")
                else prefix / child.name
            )
            relative_text = relative.as_posix()
            try:
                observed = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise WiktextractToolchainError(
                    "wiktextract_inventory_scan",
                    "toolchain descendant cannot be inspected safely",
                ) from exc
            if stat.S_ISLNK(observed.st_mode):
                _fail(
                    "wiktextract_inventory_symlink",
                    "toolchain descendants cannot be symbolic links",
                )
            if stat.S_ISDIR(observed.st_mode):
                try:
                    descriptor = os.open(
                        child.name, _directory_flags(), dir_fd=directory_descriptor
                    )
                except OSError as exc:
                    raise WiktextractToolchainError(
                        "wiktextract_inventory_scan",
                        "toolchain directory changed during verification",
                    ) from exc
                try:
                    opened = os.fstat(descriptor)
                    if (
                        not stat.S_ISDIR(opened.st_mode)
                        or (opened.st_dev, opened.st_ino)
                        != (observed.st_dev, observed.st_ino)
                    ):
                        _fail(
                            "wiktextract_inventory_scan",
                            "toolchain directory changed during verification",
                        )
                    directories.add(relative_text)
                    walk(descriptor, relative)
                    after = os.fstat(descriptor)
                    if _stable_file_facts(opened) != _stable_file_facts(after):
                        _fail(
                            "wiktextract_inventory_scan",
                            "toolchain directory changed during verification",
                        )
                finally:
                    os.close(descriptor)
                continue
            if not stat.S_ISREG(observed.st_mode):
                _fail(
                    "wiktextract_inventory_node_type",
                    "toolchain descendants must be regular files or directories",
                )
            try:
                descriptor = os.open(
                    child.name, _file_flags(), dir_fd=directory_descriptor
                )
            except OSError as exc:
                raise WiktextractToolchainError(
                    "wiktextract_inventory_scan",
                    "toolchain file changed during verification",
                ) from exc
            try:
                opened = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or (opened.st_dev, opened.st_ino)
                    != (observed.st_dev, observed.st_ino)
                ):
                    _fail(
                        "wiktextract_inventory_scan",
                        "toolchain file changed during verification",
                    )
                digest = hashlib.sha256()
                chunks: Optional[List[bytes]] = [] if relative_text in captures else None
                while True:
                    chunk = os.read(descriptor, 1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    if chunks is not None:
                        chunks.append(chunk)
                after = os.fstat(descriptor)
                if _stable_file_facts(opened) != _stable_file_facts(after):
                    _fail(
                        "wiktextract_inventory_scan",
                        "toolchain file changed while it was hashed",
                    )
                files[relative_text] = {
                    "bytes": int(opened.st_size),
                    "sha256": digest.hexdigest(),
                }
                if chunks is not None:
                    captured[relative_text] = b"".join(chunks)
            finally:
                os.close(descriptor)

    try:
        root_opened = os.fstat(root_descriptor)
        if (
            not stat.S_ISDIR(root_opened.st_mode)
            or (root_opened.st_dev, root_opened.st_ino)
            != (root_lstat.st_dev, root_lstat.st_ino)
        ):
            _fail("wiktextract_inventory_root", "toolchain root changed during access")
        walk(root_descriptor, PurePosixPath("."))
        root_after = os.fstat(root_descriptor)
        if _stable_file_facts(root_opened) != _stable_file_facts(root_after):
            _fail("wiktextract_inventory_root", "toolchain root changed during scan")
    finally:
        os.close(root_descriptor)
    return {
        "root": requested,
        "files": files,
        "directories": directories,
        "captured": captured,
    }


def _load_verified_wiktextract_artifact_inventory(
    toolchain_root: Path, *, expected_manifest_sha256: str = ""
) -> Tuple[Dict[str, Any], Dict[str, Mapping[str, Any]]]:
    scan = scan_no_follow_artifact_tree(
        toolchain_root, capture_paths=("manifest.json",)
    )
    facts = scan["files"]
    manifest_raw = scan["captured"].get("manifest.json")
    if manifest_raw is None:
        _fail("wiktextract_inventory_missing", "toolchain manifest is unavailable")
    manifest_sha256 = _sha256(manifest_raw)
    if expected_manifest_sha256 and manifest_sha256 != expected_manifest_sha256:
        _fail("wiktextract_inventory_manifest_tamper", "toolchain manifest digest differs")
    try:
        value = json.loads(manifest_raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WiktextractToolchainError(
            "wiktextract_inventory_json", "toolchain manifest is invalid"
        ) from exc
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "sealed_at",
        "entries",
        "inventory_sha256",
    }:
        _fail("wiktextract_inventory_fields", "toolchain manifest fields are not closed")
    entries = value["entries"]
    if value["schema_version"] != TOOLCHAIN_INVENTORY_SCHEMA or not isinstance(
        entries, list
    ):
        _fail("wiktextract_inventory_schema", "toolchain inventory schema is invalid")
    if value["inventory_sha256"] != inventory_digest(entries):
        _fail("wiktextract_inventory_digest", "toolchain inventory digest differs")

    expected_paths: Set[str] = set()
    expected_directories: Set[str] = set()
    entries_by_path: Dict[str, Mapping[str, Any]] = {}
    role_counts: Dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {
            "path",
            "role",
            "bytes",
            "sha256",
        }:
            _fail("wiktextract_inventory_entry", "artifact row fields are not closed")
        relative = _safe_relative_path(entry["path"])
        relative_text = relative.as_posix()
        if relative_text == "manifest.json" or relative_text in expected_paths:
            _fail("wiktextract_inventory_duplicate", "artifact path is duplicated")
        expected_paths.add(relative_text)
        entries_by_path[relative_text] = entry
        parent = relative.parent
        while parent != PurePosixPath("."):
            expected_directories.add(parent.as_posix())
            parent = parent.parent
        observed = facts.get(relative_text)
        if observed is None:
            _fail("wiktextract_inventory_artifact_missing", "artifact is missing or unsafe")
        if (
            not isinstance(entry["bytes"], int)
            or isinstance(entry["bytes"], bool)
            or entry["bytes"] != observed["bytes"]
        ):
            _fail("wiktextract_inventory_size", "artifact byte length differs")
        if (
            not isinstance(entry["sha256"], str)
            or len(entry["sha256"]) != SHA256_LENGTH
            or entry["sha256"] != observed["sha256"]
        ):
            _fail("wiktextract_inventory_artifact_tamper", "artifact digest differs")
        role = entry["role"]
        if not isinstance(role, str) or not role:
            _fail("wiktextract_inventory_role", "artifact role is invalid")
        role_counts[role] = role_counts.get(role, 0) + 1

    observed_paths = set(facts) - {"manifest.json"}
    if (
        observed_paths != expected_paths
        or scan["directories"] != expected_directories
    ):
        _fail("wiktextract_inventory_closure", "toolchain contains missing or extra nodes")
    result = {
        "ok": True,
        "manifest_sha256": manifest_sha256,
        "inventory_sha256": value["inventory_sha256"],
        "artifact_count": len(entries),
        "role_counts": dict(sorted(role_counts.items())),
        "read_only": True,
        "network_used": False,
        "state_mutated": False,
    }
    return result, entries_by_path


def verify_wiktextract_artifact_inventory(
    toolchain_root: Path,
    *,
    expected_manifest_sha256: str = "",
) -> Dict[str, Any]:
    """Verify every retained toolchain byte and reject missing/extra files."""

    result, _entries = _load_verified_wiktextract_artifact_inventory(
        toolchain_root, expected_manifest_sha256=expected_manifest_sha256
    )
    return result


def _verify_execution_binding(
    *,
    root: Path,
    requested: Path,
    expected: Mapping[str, Any],
    entries: Mapping[str, Mapping[str, Any]],
    code: str,
) -> Dict[str, Any]:
    requested_path = Path(requested)
    expected_path = root.joinpath(*PurePosixPath(expected["path"]).parts)
    if not requested_path.is_absolute() or requested_path != expected_path:
        _fail(code, "execution input is not the exact authorized checkout path")
    entry = entries.get(expected["path"])
    if entry is None or any(
        entry.get(field) != expected[field]
        for field in ("role", "bytes", "sha256")
    ):
        _fail(code, "execution input identity or authorized role differs")
    return {
        "path": expected["path"],
        "role": expected["role"],
        "bytes": expected["bytes"],
        "sha256": expected["sha256"],
    }


def verify_wiktextract_execution_inputs(
    toolchain_root: Path,
    *,
    expected_manifest_sha256: str,
    edition: str,
    fixture: Path,
    nltk_data: Path,
    override: Optional[Path] = None,
    full_dump: bool = False,
) -> Dict[str, Any]:
    """Verify the pinned inventory and authorize one exact fixture invocation."""

    if (
        not isinstance(expected_manifest_sha256, str)
        or len(expected_manifest_sha256) != SHA256_LENGTH
    ):
        _fail(
            "wiktextract_inventory_manifest_pin",
            "an exact external manifest digest is required",
        )
    root = Path(os.path.abspath(os.fspath(Path(toolchain_root))))
    inventory, entries = _load_verified_wiktextract_artifact_inventory(
        root, expected_manifest_sha256=expected_manifest_sha256
    )
    if edition not in CORE_EDITIONS:
        _fail("wiktextract_fixture_edition", "edition is outside the core-six lock")
    if full_dump:
        if edition != FULL_DUMP_FIXTURE_BINDING["edition"] or override is not None:
            _fail(
                "wiktextract_fixture_binding",
                "full-dump fixture edition or override is unauthorized",
            )
        fixture_binding = FULL_DUMP_FIXTURE_BINDING
    else:
        fixture_binding = PAGE_FIXTURE_BINDINGS[edition]
    verified_fixture = _verify_execution_binding(
        root=root,
        requested=fixture,
        expected=fixture_binding,
        entries=entries,
        code="wiktextract_fixture_binding",
    )
    verified_override = None
    if override is not None:
        expected_override = OVERRIDE_FIXTURE_BINDINGS.get(edition)
        if expected_override is None:
            _fail(
                "wiktextract_override_binding",
                "this edition has no authorized override fixture",
            )
        verified_override = _verify_execution_binding(
            root=root,
            requested=override,
            expected=expected_override,
            entries=entries,
            code="wiktextract_override_binding",
        )
    expected_nltk_root = root / "nltk-data"
    if Path(nltk_data) != expected_nltk_root:
        _fail(
            "wiktextract_runtime_data_binding",
            "NLTK data is not the exact retained checkout path",
        )
    words = _verify_execution_binding(
        root=root,
        requested=expected_nltk_root / "corpora" / "words.zip",
        expected=NLTK_WORDS_BINDING,
        entries=entries,
        code="wiktextract_runtime_data_binding",
    )
    return {
        "ok": True,
        "inventory": inventory,
        "edition": edition,
        "execution_path": "full_dump" if full_dump else "single_page",
        "fixture": verified_fixture,
        "override": verified_override,
        "runtime_data": words,
        "read_only": True,
        "network_used": False,
        "state_mutated": False,
    }


def runtime_identity_compatible(
    observed: Mapping[str, str], expected: Mapping[str, str]
) -> Tuple[bool, List[str]]:
    """Compare an observed interpreter to the exact retained identity."""

    mismatches = [
        key for key in sorted(expected) if observed.get(key) != expected.get(key)
    ]
    return not mismatches, mismatches


def _closed_mapping(
    value: Any, fields: Sequence[str], code: str
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(fields):
        _fail(code, "supervision receipt fields are not closed")
    return value


def _positive_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _expected_command_contract_sha256(
    edition: str,
    fixture: Mapping[str, Any],
    override: Optional[Mapping[str, Any]],
    *,
    full_dump: bool,
) -> str:
    contract = {
        "module": "wiktextract.wiktwords",
        "python_flags": ["-S"],
        "edition": edition,
        "fixture_sha256": fixture["sha256"],
        "fixture_path": fixture["path"],
        "fixture_role": fixture["role"],
        "override_sha256": override["sha256"] if override is not None else None,
        "override_path": override["path"] if override is not None else None,
        "override_role": override["role"] if override is not None else None,
        "execution_path": "full_dump" if full_dump else "single_page",
        "controller_only": True,
        "worker_process_count": 0,
        "fixed_layout": True,
    }
    return _sha256(canonical_json(contract).encode("utf-8"))


def validate_wiktextract_supervision_receipt(
    value: Mapping[str, Any],
) -> Dict[str, Any]:
    """Validate one fail-closed fixture supervisor receipt.

    The receipt proves enforcement for one retained fixture invocation only.
    It never converts that observation into production-scale eligibility.
    """

    top = _closed_mapping(
        value,
        (
            "schema_version",
            "scope",
            "outcome",
            "failure_code",
            "edition",
            "fixture",
            "override",
            "runtime",
            "limits",
            "observed",
            "termination",
            "outputs",
        ),
        "wiktextract_supervision_receipt_fields",
    )
    if (
        top["schema_version"] != SUPERVISION_RECEIPT_SCHEMA
        or top["scope"]
        != "offline_core_six_fixture_not_production_dump_equivalence"
        or top["edition"] not in CORE_EDITIONS
        or top["outcome"] not in ("success", "failed")
    ):
        _fail(
            "wiktextract_supervision_receipt_identity",
            "supervision receipt identity is invalid",
        )
    fixture = _closed_mapping(
        top["fixture"],
        ("path", "role", "filename", "bytes", "sha256"),
        "wiktextract_supervision_fixture",
    )
    page_binding = PAGE_FIXTURE_BINDINGS[top["edition"]]
    permitted_fixture_bindings = [page_binding]
    if top["edition"] == FULL_DUMP_FIXTURE_BINDING["edition"]:
        permitted_fixture_bindings.append(FULL_DUMP_FIXTURE_BINDING)
    if (
        not isinstance(fixture["filename"], str)
        or not fixture["filename"]
        or "/" in fixture["filename"]
        or not isinstance(fixture["path"], str)
        or not isinstance(fixture["role"], str)
        or fixture["filename"] != PurePosixPath(fixture["path"]).name
        or not _positive_integer(fixture["bytes"])
        or not isinstance(fixture["sha256"], str)
        or len(fixture["sha256"]) != SHA256_LENGTH
        or not any(
            all(
                fixture[field] == binding[field]
                for field in ("path", "role", "bytes", "sha256")
            )
            for binding in permitted_fixture_bindings
        )
    ):
        _fail("wiktextract_supervision_fixture", "fixture identity is invalid")
    override = top["override"]
    if override is not None:
        override = _closed_mapping(
            override,
            ("path", "role", "filename", "bytes", "sha256"),
            "wiktextract_supervision_override",
        )
        expected_override = OVERRIDE_FIXTURE_BINDINGS.get(top["edition"])
        if (
            expected_override is None
            or not isinstance(override["path"], str)
            or not isinstance(override["role"], str)
            or not isinstance(override["filename"], str)
            or override["filename"] != PurePosixPath(override["path"]).name
            or any(
                override[field] != expected_override[field]
                for field in ("path", "role", "bytes", "sha256")
            )
        ):
            _fail(
                "wiktextract_supervision_override",
                "override fixture identity is invalid",
            )
    full_dump = fixture["path"] == FULL_DUMP_FIXTURE_BINDING["path"]
    if full_dump and override is not None:
        _fail(
            "wiktextract_supervision_override",
            "the full-dump fixture cannot carry an override",
        )
    expected_page_override = (
        None if full_dump else OVERRIDE_FIXTURE_BINDINGS.get(top["edition"])
    )
    if (expected_page_override is None) != (override is None):
        _fail(
            "wiktextract_supervision_override",
            "the exact fixture invocation override differs",
        )
    runtime = _closed_mapping(
        top["runtime"],
        (
            "python_sha256",
            "harness_sha256",
            "supervisor_sha256",
            "launcher_sha256",
            "sampler_backend",
            "sandbox_profile_sha256",
            "environment_sha256",
            "command_contract_sha256",
            "sealed_environment",
            "inventory_verification",
            "no_follow_descendant_scan",
            "descriptor_staging",
        ),
        "wiktextract_supervision_runtime",
    )
    expected_runtime_digests = {
        "python_sha256": EXPECTED_RUNTIME_PYTHON_SHA256,
        "harness_sha256": EXPECTED_HARNESS_SHA256,
        "supervisor_sha256": EXPECTED_SUPERVISOR_SHA256,
        "launcher_sha256": EXPECTED_LAUNCHER_SHA256,
        "sandbox_profile_sha256": EXPECTED_SANDBOX_PROFILE_SHA256,
        "environment_sha256": EXPECTED_ENVIRONMENT_SHA256,
        "command_contract_sha256": _expected_command_contract_sha256(
            top["edition"], fixture, override, full_dump=full_dump
        ),
    }
    if any(runtime[field] != expected for field, expected in expected_runtime_digests.items()):
        _fail("wiktextract_supervision_runtime", "runtime digest differs")
    if (
        runtime["sampler_backend"]
        != "macos_libproc_proc_listchildpids_proc_pidinfo"
        or runtime["inventory_verification"]
        != "external_manifest_verified_then_descriptor_staged_and_postchecked"
        or runtime["no_follow_descendant_scan"] is not True
        or runtime["descriptor_staging"] is not True
        or runtime["sealed_environment"] != expected_sealed_environment()
    ):
        _fail("wiktextract_supervision_runtime", "runtime custody identity is invalid")
    limits = _closed_mapping(
        top["limits"],
        (
            "process_tree_rss_bytes",
            "aggregate_output_bytes",
            "wall_deadline_seconds",
            "cpu_seconds",
            "per_file_bytes",
            "open_files",
            "poll_interval_ms",
        ),
        "wiktextract_supervision_limits",
    )
    if dict(limits) != dict(SUPERVISION_LIMITS):
        _fail("wiktextract_supervision_limits", "resource limits differ")
    observed = _closed_mapping(
        top["observed"],
        (
            "peak_process_tree_rss_bytes",
            "peak_process_count",
            "peak_output_bytes",
            "sample_count",
            "elapsed_ms",
            "extractor_returncode",
        ),
        "wiktextract_supervision_observed",
    )
    if not all(
        isinstance(observed[field], int)
        and not isinstance(observed[field], bool)
        and observed[field] >= 0
        for field in (
            "peak_process_tree_rss_bytes",
            "peak_process_count",
            "peak_output_bytes",
            "sample_count",
            "elapsed_ms",
        )
    ) or not isinstance(observed["extractor_returncode"], int):
        _fail("wiktextract_supervision_observed", "resource observation is invalid")
    termination = _closed_mapping(
        top["termination"],
        (
            "triggered",
            "process_group_isolated",
            "recursive_descendants_accounted",
            "partial_outputs_removed",
        ),
        "wiktextract_supervision_termination",
    )
    if (
        not all(isinstance(item, bool) for item in termination.values())
        or termination["process_group_isolated"] is not True
        or termination["recursive_descendants_accounted"] is not True
    ):
        _fail(
            "wiktextract_supervision_termination",
            "termination postcondition is invalid",
        )
    outputs = top["outputs"]
    if not isinstance(outputs, list):
        _fail("wiktextract_supervision_outputs", "outputs must be a list")
    output_roles = []
    for row in outputs:
        item = _closed_mapping(
            row,
            ("role", "filename", "bytes", "sha256"),
            "wiktextract_supervision_output",
        )
        if (
            item["role"]
            not in {
                "raw_jsonl",
                "parser_errors",
                "supervisor_stdout",
                "supervisor_stderr",
            }
            or not isinstance(item["filename"], str)
            or not item["filename"]
            or "/" in item["filename"]
            or not isinstance(item["bytes"], int)
            or isinstance(item["bytes"], bool)
            or item["bytes"] < 0
            or not isinstance(item["sha256"], str)
            or len(item["sha256"]) != SHA256_LENGTH
        ):
            _fail("wiktextract_supervision_output", "output row is invalid")
        output_roles.append(item["role"])
    success = top["outcome"] == "success"
    if success:
        expected_outputs = exact_supervised_golden_outputs(
            top["edition"], full_dump=full_dump
        )
        if (
            top["failure_code"] is not None
            or observed["extractor_returncode"] != 0
            or observed["sample_count"] <= 0
            or observed["peak_process_count"] <= 0
            or observed["peak_process_tree_rss_bytes"]
            > limits["process_tree_rss_bytes"]
            or observed["peak_output_bytes"] > limits["aggregate_output_bytes"]
            or observed["elapsed_ms"] > limits["wall_deadline_seconds"] * 1000 + 2000
            or termination["triggered"] is not False
            or termination["partial_outputs_removed"] is not False
            or outputs != expected_outputs
        ):
            _fail(
                "wiktextract_supervision_success",
                "successful supervision postconditions are invalid",
            )
    else:
        if (
            not isinstance(top["failure_code"], str)
            or not top["failure_code"]
            or outputs
            or termination["partial_outputs_removed"] is not True
        ):
            _fail(
                "wiktextract_supervision_failure",
                "failed supervision postconditions are invalid",
            )
    return {
        "ok": True,
        "fixture_scope_only": True,
        "production_execution_eligible": False,
        "outcome": top["outcome"],
        "edition": top["edition"],
        "receipt_sha256": _sha256(canonical_json(top).encode("utf-8")),
    }
