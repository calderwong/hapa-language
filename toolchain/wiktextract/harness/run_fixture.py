#!/usr/bin/env python3
"""Execute one retained Wiktextract fixture under a fail-closed supervisor."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import sys
import tempfile

sys.dont_write_bytecode = True

from supervisor import MacOSProcessTreeSampler, SupervisionError, supervise


EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
FIXED_TIMESTAMP = "2026-07-01T00:00:00Z"
CPU_SECONDS = 300
MAX_FILE_BYTES = 67_108_864
MAX_OPEN_FILES = 256
PROCESS_TREE_RSS_BYTES = 1_073_741_824
WALL_DEADLINE_SECONDS = 300
POLL_INTERVAL_SECONDS = 0.05
EXPECTED_PYTHON_SHA256 = "1699bf8aa705a8bb71613bef5cdd7d7c8c9d9a188a841f41679aa9b5830b8f60"
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
SANDBOX_PROFILE = "(version 1)(allow default)(deny network*)(deny process-fork)"
RECEIPT_SCHEMA = "hapa.language.wiktextract-supervision-receipt.v2"
TOOLCHAIN_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = TOOLCHAIN_ROOT.parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from hapa_language.source_locks import load_source_lock_bundle
from hapa_language.wiktextract_toolchain import verify_wiktextract_execution_inputs


def existing_absolute_file(value: str) -> Path:
    path = Path(value)
    # A standard venv interpreter is an absolute symlink into its retained
    # runtime; all other inputs are rejected by their dedicated checks below.
    if not path.is_absolute() or not path.is_file():
        raise argparse.ArgumentTypeError("must resolve from an absolute file path")
    return path


def absolute_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("must be an absolute path")
    return path


def apply_limits() -> None:
    """Apply the exact enforceable per-fixture CPU, file, and descriptor caps."""

    # macOS sandbox-exec may refuse lowering a hard limit.  A closed harness
    # cannot raise its own soft limit, so retaining the inherited hard value is
    # sufficient and makes the profile portable across launch contexts.
    for kind, maximum in (
        (resource.RLIMIT_CPU, CPU_SECONDS),
        (resource.RLIMIT_FSIZE, MAX_FILE_BYTES),
        (resource.RLIMIT_NOFILE, MAX_OPEN_FILES),
    ):
        _, inherited_hard = resource.getrlimit(kind)
        resource.setrlimit(kind, (maximum, inherited_hard))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def require_empty_directory(path: Path) -> None:
    if not path.is_dir() or path.is_symlink() or path.resolve() != path:
        raise ValueError("runtime directories must be canonical and non-symlinked")
    if any(path.iterdir()):
        raise ValueError("runtime directories must be dedicated and empty")


def clear_directory(path: Path) -> None:
    """Remove incomplete caller-owned output without following symlinks."""

    for child in tuple(path.iterdir()):
        metadata = child.lstat()
        if stat.S_ISDIR(metadata.st_mode) and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def clear_output_scratch(path: Path, retained: tuple) -> None:
    retained_paths = set(retained)
    for child in tuple(path.iterdir()):
        if child in retained_paths:
            continue
        metadata = child.lstat()
        if stat.S_ISDIR(metadata.st_mode) and not child.is_symlink():
            shutil.rmtree(child)
        elif stat.S_ISREG(metadata.st_mode):
            child.unlink()
        else:
            raise ValueError("scratch output contains an unsafe node")


def atomic_receipt(path: Path, value: object) -> None:
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw) > 65_536:
        raise ValueError("supervision receipt exceeds its closed byte cap")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".wiktextract-receipt-", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            raise ValueError("receipt target became occupied")
        os.rename(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def output_row(role: str, path: Path) -> dict:
    return {
        "role": role,
        "filename": path.name,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True, type=existing_absolute_file)
    parser.add_argument("--edition", required=True, choices=EDITIONS)
    parser.add_argument("--fixture", required=True, type=existing_absolute_file)
    parser.add_argument("--db-path", required=True, type=absolute_path)
    parser.add_argument("--out", required=True, type=absolute_path)
    parser.add_argument("--errors", required=True, type=absolute_path)
    parser.add_argument("--receipt", required=True, type=absolute_path)
    parser.add_argument("--home", required=True, type=absolute_path)
    parser.add_argument("--tmp", required=True, type=absolute_path)
    parser.add_argument("--nltk-data", required=True, type=absolute_path)
    parser.add_argument("--override", type=existing_absolute_file)
    parser.add_argument("--full-dump", action="store_true")
    args = parser.parse_args()

    try:
        if Path(__file__).absolute() != Path(__file__).resolve(strict=True):
            raise ValueError("the execution harness must not be reached through a symlink")
        source_locks = load_source_lock_bundle(REPOSITORY_ROOT / "data")
        expected_manifest_sha256 = source_locks["wiktextract"][
            "artifact_inventory"
        ]["manifest_sha256"]
        input_verification = verify_wiktextract_execution_inputs(
            TOOLCHAIN_ROOT,
            expected_manifest_sha256=expected_manifest_sha256,
            edition=args.edition,
            fixture=args.fixture,
            override=args.override,
            full_dump=args.full_dump,
            nltk_data=args.nltk_data,
        )
        if Path(sys.executable).resolve() != args.python.resolve():
            raise ValueError("the supervisor must run under the retained interpreter")
        if sha256(args.python.resolve()) != EXPECTED_PYTHON_SHA256:
            raise ValueError("retained interpreter digest differs")
        if input_verification["fixture"]["bytes"] > MAX_FILE_BYTES:
            raise ValueError("fixture exceeds the closed input byte cap")
        if (
            input_verification["override"] is not None
            and input_verification["override"]["bytes"] > MAX_FILE_BYTES
        ):
            raise ValueError("override exceeds the closed input byte cap")
        output_parent = args.db_path.parent
        if len({output_parent, args.out.parent, args.errors.parent, args.receipt.parent}) != 1:
            raise ValueError("all durable outputs must share one dedicated directory")
        for directory in (args.home, args.tmp, output_parent):
            require_empty_directory(directory)
        if len({args.home, args.tmp, output_parent}) != 3:
            raise ValueError("runtime directories must be distinct")
        for target in (args.db_path, args.out, args.errors, args.receipt):
            if target.exists():
                raise ValueError("output targets must be absent")
        if not SANDBOX_EXEC.is_file():
            raise ValueError("macOS sandbox-exec is unavailable")
        sampler = MacOSProcessTreeSampler()
    except (OSError, ValueError, SupervisionError) as exc:
        parser.error(str(exc))

    extractor_command = [
        str(args.python),
        "-m",
        "wiktextract.wiktwords",
        "--edition",
        args.edition,
        "--language-code",
        args.edition,
        "--all",
        "--num-processes",
        "1",
        "--quiet",
        "--db-path",
        str(args.db_path),
        "--out",
        str(args.out),
        "--errors",
        str(args.errors),
    ]
    if args.full_dump:
        extractor_command.append(str(args.fixture))
    else:
        extractor_command.extend(("--page", str(args.fixture)))
    if args.override is not None:
        extractor_command.extend(("--override", str(args.override)))

    environment = {
        "HOME": str(args.home),
        "TMPDIR": str(args.tmp),
        "PATH": str(args.python.parent),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONHASHSEED": "0",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "WTP_OFFLINE": "1",
        "WTP_FIXED_TIMESTAMP": FIXED_TIMESTAMP,
        "NLTK_DATA": str(args.nltk_data),
    }
    environment_contract = {
        **environment,
        "HOME": "<empty-home>",
        "TMPDIR": "<empty-tmp>",
        "PATH": "<retained-python-bin>",
        "NLTK_DATA": "<retained-nltk-data>",
    }
    command = [str(SANDBOX_EXEC), "-p", SANDBOX_PROFILE, *extractor_command]
    stdout_path = output_parent / "supervisor.stdout"
    stderr_path = output_parent / "supervisor.stderr"
    command_contract = {
        "module": "wiktextract.wiktwords",
        "edition": args.edition,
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
        "execution_path": "full_dump" if args.full_dump else "single_page",
        "controller_only": True,
        "worker_process_count": 0,
    }
    result = None
    try:
        with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
            result = supervise(
                command,
                environment=environment,
                watch_roots=(args.home, args.tmp, output_parent),
                process_tree_rss_limit_bytes=PROCESS_TREE_RSS_BYTES,
                aggregate_output_limit_bytes=MAX_FILE_BYTES,
                wall_deadline_seconds=WALL_DEADLINE_SECONDS,
                poll_interval_seconds=POLL_INTERVAL_SECONDS,
                stdout=stdout,
                stderr=stderr,
                child_setup=apply_limits,
                sampler=sampler,
            )
    except (OSError, SupervisionError) as exc:
        for directory in (args.home, args.tmp, output_parent):
            clear_directory(directory)
        parser.error("supervision failed closed: %s" % exc)

    success = result.outcome == "success"
    failure_code = None if success else result.failure_code
    if success:
        try:
            postflight = verify_wiktextract_execution_inputs(
                TOOLCHAIN_ROOT,
                expected_manifest_sha256=expected_manifest_sha256,
                edition=args.edition,
                fixture=args.fixture,
                override=args.override,
                full_dump=args.full_dump,
                nltk_data=args.nltk_data,
            )
            if postflight != input_verification:
                raise ValueError("execution input verification changed during the run")
        except (OSError, ValueError):
            success = False
            failure_code = "execution_input_postflight_failed"
    outputs = []
    if success:
        required = (
            ("raw_jsonl", args.out),
            ("parser_errors", args.errors),
            ("supervisor_stdout", stdout_path),
            ("supervisor_stderr", stderr_path),
        )
        if not all(path.is_file() and not path.is_symlink() for _, path in required):
            success = False
            failure_code = "required_output_missing_or_unsafe"
        else:
            failure_code = None
            outputs = [output_row(role, path) for role, path in required]
    # The parser database and runtime directories are scratch.  Remove them on
    # success; remove every partial output on failure before writing the only
    # durable failure artifact, the typed receipt.
    if success:
        try:
            clear_output_scratch(
                output_parent,
                (args.out, args.errors, stdout_path, stderr_path),
            )
            clear_directory(args.home)
            clear_directory(args.tmp)
        except (OSError, ValueError):
            success = False
            failure_code = "scratch_output_cleanup_failed"
    if not success:
        for directory in (args.home, args.tmp, output_parent):
            clear_directory(directory)
        outputs = []

    receipt = {
        "schema_version": RECEIPT_SCHEMA,
        "scope": "offline_core_six_fixture_not_production_dump_equivalence",
        "outcome": "success" if success else "failed",
        "failure_code": None if success else failure_code,
        "edition": args.edition,
        "fixture": {
            "path": input_verification["fixture"]["path"],
            "role": input_verification["fixture"]["role"],
            "filename": Path(input_verification["fixture"]["path"]).name,
            "bytes": input_verification["fixture"]["bytes"],
            "sha256": input_verification["fixture"]["sha256"],
        },
        "override": (
            {
                "path": input_verification["override"]["path"],
                "role": input_verification["override"]["role"],
                "filename": Path(input_verification["override"]["path"]).name,
                "bytes": input_verification["override"]["bytes"],
                "sha256": input_verification["override"]["sha256"],
            }
            if input_verification["override"] is not None
            else None
        ),
        "runtime": {
            "python_sha256": EXPECTED_PYTHON_SHA256,
            "harness_sha256": sha256(Path(__file__).resolve()),
            "supervisor_sha256": sha256(
                TOOLCHAIN_ROOT / "harness" / "supervisor.py"
            ),
            "sampler_backend": sampler.backend,
            "sandbox_profile_sha256": hashlib.sha256(
                SANDBOX_PROFILE.encode("utf-8")
            ).hexdigest(),
            "environment_sha256": hashlib.sha256(
                canonical_json(environment_contract).encode("utf-8")
            ).hexdigest(),
            "command_contract_sha256": hashlib.sha256(
                canonical_json(command_contract).encode("utf-8")
            ).hexdigest(),
            "inventory_verification": "external_manifest_pin_verified_pre_and_post_execution",
            "no_follow_descendant_scan": True,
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
    atomic_receipt(args.receipt, receipt)
    return 0 if success else 70


if __name__ == "__main__":
    raise SystemExit(main())
