"""Pure verification helpers for the retained Wiktextract toolchain.

This module never installs, extracts, downloads, or mutates application state.
It validates checkout custody and canonicalizes already-produced JSON Lines
while preserving edition-specific schemas.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Sequence, Tuple, Union

from .events import canonical_json


CORE_EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
TOOLCHAIN_INVENTORY_SCHEMA = "hapa.language.wiktextract-artifact-inventory.v1"
SUPERVISION_RECEIPT_SCHEMA = "hapa.language.wiktextract-supervision-receipt.v1"
SHA256_LENGTH = 64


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


def verify_wiktextract_artifact_inventory(
    toolchain_root: Path,
    *,
    expected_manifest_sha256: str = "",
) -> Dict[str, Any]:
    """Verify every retained toolchain byte and reject missing/extra files."""

    root = Path(toolchain_root)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        _fail("wiktextract_inventory_missing", "toolchain manifest is unavailable")
    manifest_raw = manifest_path.read_bytes()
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

    expected_paths = set()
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
        if relative_text in expected_paths:
            _fail("wiktextract_inventory_duplicate", "artifact path is duplicated")
        expected_paths.add(relative_text)
        path = root.joinpath(*relative.parts)
        if not path.is_file() or path.is_symlink():
            _fail("wiktextract_inventory_artifact_missing", "artifact is missing or unsafe")
        raw = path.read_bytes()
        if (
            not isinstance(entry["bytes"], int)
            or isinstance(entry["bytes"], bool)
            or entry["bytes"] != len(raw)
        ):
            _fail("wiktextract_inventory_size", "artifact byte length differs")
        if (
            not isinstance(entry["sha256"], str)
            or len(entry["sha256"]) != SHA256_LENGTH
            or entry["sha256"] != _sha256(raw)
        ):
            _fail("wiktextract_inventory_artifact_tamper", "artifact digest differs")
        role = entry["role"]
        if not isinstance(role, str) or not role:
            _fail("wiktextract_inventory_role", "artifact role is invalid")
        role_counts[role] = role_counts.get(role, 0) + 1

    observed_paths = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path != manifest_path
    }
    if observed_paths != expected_paths:
        _fail("wiktextract_inventory_closure", "toolchain contains missing or extra files")
    return {
        "ok": True,
        "manifest_sha256": manifest_sha256,
        "inventory_sha256": value["inventory_sha256"],
        "artifact_count": len(entries),
        "role_counts": dict(sorted(role_counts.items())),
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
        ("filename", "bytes", "sha256"),
        "wiktextract_supervision_fixture",
    )
    if (
        not isinstance(fixture["filename"], str)
        or not fixture["filename"]
        or "/" in fixture["filename"]
        or not _positive_integer(fixture["bytes"])
        or not isinstance(fixture["sha256"], str)
        or len(fixture["sha256"]) != SHA256_LENGTH
    ):
        _fail("wiktextract_supervision_fixture", "fixture identity is invalid")
    runtime = _closed_mapping(
        top["runtime"],
        (
            "python_sha256",
            "harness_sha256",
            "supervisor_sha256",
            "sampler_backend",
            "sandbox_profile_sha256",
            "environment_sha256",
            "command_contract_sha256",
        ),
        "wiktextract_supervision_runtime",
    )
    for field in (
        "python_sha256",
        "harness_sha256",
        "supervisor_sha256",
        "sandbox_profile_sha256",
        "environment_sha256",
        "command_contract_sha256",
    ):
        if not isinstance(runtime[field], str) or len(runtime[field]) != SHA256_LENGTH:
            _fail("wiktextract_supervision_runtime", "runtime digest is invalid")
    if runtime["sampler_backend"] != (
        "macos_libproc_proc_listchildpids_proc_pidinfo"
    ):
        _fail("wiktextract_supervision_runtime", "RSS sampler is not the locked backend")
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
    if not all(_positive_integer(value) for value in limits.values()):
        _fail("wiktextract_supervision_limits", "resource limit is invalid")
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
            or sorted(output_roles)
            != sorted(
                (
                    "raw_jsonl",
                    "parser_errors",
                    "supervisor_stdout",
                    "supervisor_stderr",
                )
            )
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
