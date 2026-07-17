#!/usr/bin/env python3
"""Staged Wiktextract fixture harness.

This checkout-owned module is deliberately not a command-line entry point.
Only ``hapa_language.wiktextract_launcher`` may import a descriptor-copied
instance and call it with the one-use, in-memory object-identity capability it
created for that import.  Direct execution exits before supervisor code is
loaded.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import sys
from typing import Any, Mapping, Optional


sys.dont_write_bytecode = True

if __name__ == "__main__":
    raise SystemExit(
        "direct harness execution is prohibited; use "
        "python -m hapa_language.wiktextract_launcher"
    )


EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
FIXED_TIMESTAMP = "2026-07-01T00:00:00Z"
CPU_SECONDS = 300
MAX_FILE_BYTES = 67_108_864
MAX_OPEN_FILES = 256
PROCESS_TREE_RSS_BYTES = 1_073_741_824
WALL_DEADLINE_SECONDS = 300
POLL_INTERVAL_SECONDS = 0.05
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
SANDBOX_PROFILE = "(version 1)(allow default)(deny network*)(deny process-fork)"
RECEIPT_SCHEMA = "hapa.language.wiktextract-supervision-receipt.v3"


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _closed_mapping(value: Any, fields: tuple[str, ...], label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(fields):
        raise ValueError("%s fields are not closed" % label)
    return value


def _exact_directory(value: Any, *, parent: Optional[Path] = None) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or not path.is_dir()
        or path.is_symlink()
        or path.resolve(strict=True) != path
    ):
        raise ValueError("staged runtime directory is unsafe")
    if parent is not None and parent not in path.parents:
        raise ValueError("staged runtime directory escapes its owner")
    return path


def _exact_file(value: Any, *, parent: Path) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or not path.is_file()
        or path.is_symlink()
        or path.resolve(strict=True) != path
        or parent not in path.parents
    ):
        raise ValueError("staged runtime file is unsafe")
    observed = path.stat()
    if not stat.S_ISREG(observed.st_mode) or observed.st_nlink != 1:
        raise ValueError("staged runtime file is not single-link regular data")
    return path


def _require_empty_directory(path: Path) -> None:
    if any(path.iterdir()):
        raise ValueError("runtime directories must be dedicated and empty")


def _clear_directory(path: Path) -> None:
    """Remove incomplete output without following unexpected nodes."""

    for child in tuple(path.iterdir()):
        metadata = child.lstat()
        if stat.S_ISDIR(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode):
            shutil.rmtree(child)
        elif stat.S_ISREG(metadata.st_mode):
            child.unlink()
        else:
            raise ValueError("runtime cleanup encountered an unsafe node")


def _clear_output_scratch(path: Path, retained: tuple[Path, ...]) -> None:
    retained_paths = set(retained)
    for child in tuple(path.iterdir()):
        if child in retained_paths:
            continue
        metadata = child.lstat()
        if stat.S_ISDIR(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode):
            shutil.rmtree(child)
        elif stat.S_ISREG(metadata.st_mode):
            child.unlink()
        else:
            raise ValueError("scratch output contains an unsafe node")


def _output_row(role: str, path: Path) -> dict[str, Any]:
    os.chmod(path, 0o600, follow_symlinks=False)
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
        or stat.S_IMODE(metadata.st_mode) != 0o600
    ):
        raise ValueError("required output is not single-link regular data")
    return {
        "role": role,
        "filename": path.name,
        "bytes": int(metadata.st_size),
        "sha256": _sha256(path),
    }


def _apply_limits() -> None:
    for kind, maximum in (
        (resource.RLIMIT_CPU, CPU_SECONDS),
        (resource.RLIMIT_FSIZE, MAX_FILE_BYTES),
        (resource.RLIMIT_NOFILE, MAX_OPEN_FILES),
    ):
        _, inherited_hard = resource.getrlimit(kind)
        resource.setrlimit(kind, (maximum, inherited_hard))


def _load_staged_supervisor(path: Path):
    spec = importlib.util.spec_from_file_location(
        "_hapa_staged_wiktextract_supervisor", str(path)
    )
    if spec is None or spec.loader is None:
        raise ValueError("staged supervisor cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def run_verified_launch(context: Mapping[str, Any], capability: object) -> dict[str, Any]:
    """Run one already-verified staged invocation.

    The capability is consumed before supervisor import.  It cannot be
    represented in CLI/JSON/pickle input and a replay receives a different
    object identity.
    """

    injected = globals().get("_HAPA_TRUSTED_LAUNCH_CAPABILITY")
    if injected is None or capability is not injected:
        raise PermissionError("trusted launcher capability is absent")
    globals()["_HAPA_TRUSTED_LAUNCH_CAPABILITY"] = None

    value = _closed_mapping(
        context,
        (
            "workspace",
            "stage_root",
            "supervisor",
            "python",
            "site_packages",
            "working_directory",
            "home",
            "tmp",
            "output",
            "nltk_data",
            "fixture",
            "override",
            "edition",
            "full_dump",
            "input_verification",
            "expected_outputs",
            "runtime",
            "sealed_environment",
        ),
        "launcher context",
    )
    workspace = _exact_directory(value["workspace"])
    stage_root = _exact_directory(value["stage_root"], parent=workspace)
    supervisor_path = _exact_file(value["supervisor"], parent=stage_root)
    if supervisor_path.parent != Path(__file__).resolve(strict=True).parent:
        raise ValueError("supervisor is not adjacent to the staged harness")
    python = _exact_file(value["python"], parent=stage_root)
    site_packages = _exact_directory(value["site_packages"], parent=stage_root)
    working_directory = _exact_directory(value["working_directory"], parent=workspace)
    home = _exact_directory(value["home"], parent=workspace)
    tmp = _exact_directory(value["tmp"], parent=workspace)
    output = _exact_directory(value["output"], parent=workspace)
    nltk_data = _exact_directory(value["nltk_data"], parent=stage_root)
    fixture = _exact_file(value["fixture"], parent=stage_root)
    override = None
    if value["override"] is not None:
        override = _exact_file(value["override"], parent=stage_root)
    edition = value["edition"]
    full_dump = value["full_dump"]
    if edition not in EDITIONS or not isinstance(full_dump, bool):
        raise ValueError("fixture execution identity is invalid")
    if full_dump and (edition != "en" or override is not None):
        raise ValueError("full-dump fixture invocation is invalid")
    for directory in (home, tmp, output, working_directory):
        _require_empty_directory(directory)
    if not SANDBOX_EXEC.is_file() or SANDBOX_EXEC.is_symlink():
        raise ValueError("macOS sandbox-exec is unavailable")

    supervisor = _load_staged_supervisor(supervisor_path)
    sampler = supervisor.MacOSProcessTreeSampler()
    input_verification = value["input_verification"]
    runtime = value["runtime"]
    sealed_environment = value["sealed_environment"]

    db_path = output / (edition + ".db")
    out_path = output / (edition + ".jsonl")
    errors_path = output / (edition + "-errors.json")
    stdout_path = output / "supervisor.stdout"
    stderr_path = output / "supervisor.stderr"
    for target in (db_path, out_path, errors_path, stdout_path, stderr_path):
        if target.exists() or target.is_symlink():
            raise ValueError("output target became occupied")

    extractor_command = [
        str(python),
        "-S",
        "-m",
        "wiktextract.wiktwords",
        "--edition",
        edition,
        "--language-code",
        edition,
        "--all",
        "--num-processes",
        "1",
        "--quiet",
        "--db-path",
        str(db_path),
        "--out",
        str(out_path),
        "--errors",
        str(errors_path),
    ]
    if full_dump:
        extractor_command.append(str(fixture))
    else:
        extractor_command.extend(("--page", str(fixture)))
    if override is not None:
        extractor_command.extend(("--override", str(override)))

    environment = {
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "PATH": str(python.parent),
        "PYTHONPATH": str(site_packages),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONHASHSEED": "0",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "WTP_OFFLINE": "1",
        "WTP_FIXED_TIMESTAMP": FIXED_TIMESTAMP,
        "NLTK_DATA": str(nltk_data),
    }
    environment_contract = {
        **environment,
        "HOME": "<workspace>/home",
        "TMPDIR": "<workspace>/tmp",
        "PATH": "<stage>/runtime/python/bin",
        "PYTHONPATH": "<stage>/environment/site-packages",
        "NLTK_DATA": "<stage>/inputs/nltk-data",
    }
    command_contract = {
        "module": "wiktextract.wiktwords",
        "python_flags": ["-S"],
        "edition": edition,
        "fixture_sha256": input_verification["fixture"]["sha256"],
        "fixture_path": input_verification["fixture"]["path"],
        "fixture_role": input_verification["fixture"]["role"],
        "override_sha256": (
            input_verification["override"]["sha256"]
            if input_verification["override"] is not None
            else None
        ),
        "override_path": (
            input_verification["override"]["path"]
            if input_verification["override"] is not None
            else None
        ),
        "override_role": (
            input_verification["override"]["role"]
            if input_verification["override"] is not None
            else None
        ),
        "execution_path": "full_dump" if full_dump else "single_page",
        "controller_only": True,
        "worker_process_count": 0,
        "fixed_layout": True,
    }
    command = [str(SANDBOX_EXEC), "-p", SANDBOX_PROFILE, *extractor_command]
    result = None
    try:
        with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
            result = supervisor.supervise(
                command,
                environment=environment,
                working_directory=working_directory,
                watch_roots=(home, tmp, output),
                process_tree_rss_limit_bytes=PROCESS_TREE_RSS_BYTES,
                aggregate_output_limit_bytes=MAX_FILE_BYTES,
                wall_deadline_seconds=WALL_DEADLINE_SECONDS,
                poll_interval_seconds=POLL_INTERVAL_SECONDS,
                stdout=stdout,
                stderr=stderr,
                child_setup=_apply_limits,
                sampler=sampler,
            )
    except (OSError, ValueError, supervisor.SupervisionError) as exc:
        for directory in (home, tmp, output):
            _clear_directory(directory)
        raise RuntimeError("supervision failed closed: %s" % exc) from exc

    success = result.outcome == "success"
    failure_code = None if success else result.failure_code
    outputs: list[dict[str, Any]] = []
    if success:
        required = (
            ("raw_jsonl", out_path),
            ("parser_errors", errors_path),
            ("supervisor_stdout", stdout_path),
            ("supervisor_stderr", stderr_path),
        )
        try:
            outputs = [_output_row(role, path) for role, path in required]
            if outputs != value["expected_outputs"]:
                raise ValueError("fixture outputs differ from the exact retained goldens")
        except (OSError, ValueError):
            success = False
            failure_code = "exact_golden_output_mismatch"

    if success:
        try:
            _clear_output_scratch(output, (out_path, errors_path, stdout_path, stderr_path))
            _clear_directory(home)
            _clear_directory(tmp)
        except (OSError, ValueError):
            success = False
            failure_code = "scratch_output_cleanup_failed"
    if not success:
        for directory in (home, tmp, output):
            _clear_directory(directory)
        outputs = []

    receipt = {
        "schema_version": RECEIPT_SCHEMA,
        "scope": "offline_core_six_fixture_not_production_dump_equivalence",
        "outcome": "success" if success else "failed",
        "failure_code": None if success else failure_code,
        "edition": edition,
        "fixture": {
            **input_verification["fixture"],
            "filename": Path(input_verification["fixture"]["path"]).name,
        },
        "override": (
            {
                **input_verification["override"],
                "filename": Path(input_verification["override"]["path"]).name,
            }
            if input_verification["override"] is not None
            else None
        ),
        "runtime": {
            "python_sha256": runtime["python_sha256"],
            "harness_sha256": runtime["harness_sha256"],
            "supervisor_sha256": runtime["supervisor_sha256"],
            "launcher_sha256": runtime["launcher_sha256"],
            "sampler_backend": sampler.backend,
            "sandbox_profile_sha256": hashlib.sha256(
                SANDBOX_PROFILE.encode("utf-8")
            ).hexdigest(),
            "environment_sha256": hashlib.sha256(
                _canonical_json(environment_contract).encode("utf-8")
            ).hexdigest(),
            "command_contract_sha256": hashlib.sha256(
                _canonical_json(command_contract).encode("utf-8")
            ).hexdigest(),
            "sealed_environment": sealed_environment,
            "inventory_verification": (
                "external_manifest_verified_then_descriptor_staged_and_postchecked"
            ),
            "no_follow_descendant_scan": True,
            "descriptor_staging": True,
        },
        "limits": {
            "process_tree_rss_bytes": PROCESS_TREE_RSS_BYTES,
            "aggregate_output_bytes": MAX_FILE_BYTES,
            "wall_deadline_seconds": WALL_DEADLINE_SECONDS,
            "cpu_seconds": CPU_SECONDS,
            "per_file_bytes": MAX_FILE_BYTES,
            "open_files": MAX_OPEN_FILES,
            "poll_interval_ms": int(POLL_INTERVAL_SECONDS * 1000),
        },
        "observed": {
            "peak_process_tree_rss_bytes": result.peak_process_tree_rss_bytes,
            "peak_process_count": result.peak_process_count,
            "peak_output_bytes": result.peak_output_bytes,
            "sample_count": result.sample_count,
            "elapsed_ms": result.elapsed_ms,
            "extractor_returncode": result.extractor_returncode,
        },
        "termination": {
            "triggered": result.termination_triggered,
            "process_group_isolated": True,
            "recursive_descendants_accounted": True,
            "partial_outputs_removed": not success,
        },
        "outputs": outputs,
    }
    return receipt
