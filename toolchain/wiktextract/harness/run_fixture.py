#!/usr/bin/env python3
"""Execute one retained Wiktextract fixture under the closed resource profile.

This checkout-custody harness performs no downloads and accepts no arbitrary
extractor arguments.  The caller is still required to place this process under
the retained macOS sandbox policy, which denies network and process forks.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import resource


EDITIONS = ("en", "it", "ja", "zh", "vi", "ko")
FIXED_TIMESTAMP = "2026-07-01T00:00:00Z"
CPU_SECONDS = 300
MAX_FILE_BYTES = 67_108_864
MAX_OPEN_FILES = 256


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True, type=existing_absolute_file)
    parser.add_argument("--edition", required=True, choices=EDITIONS)
    parser.add_argument("--fixture", required=True, type=existing_absolute_file)
    parser.add_argument("--db-path", required=True, type=absolute_path)
    parser.add_argument("--out", required=True, type=absolute_path)
    parser.add_argument("--errors", required=True, type=absolute_path)
    parser.add_argument("--home", required=True, type=absolute_path)
    parser.add_argument("--tmp", required=True, type=absolute_path)
    parser.add_argument("--nltk-data", required=True, type=absolute_path)
    parser.add_argument("--override", type=existing_absolute_file)
    args = parser.parse_args()

    if args.fixture.is_symlink() or (args.override is not None and args.override.is_symlink()):
        parser.error("fixture and override files may not be symlinks")

    for directory in (args.home, args.tmp, args.nltk_data):
        if not directory.is_dir() or directory.is_symlink():
            parser.error("runtime directories must exist and may not be symlinks")
    for target in (args.db_path, args.out, args.errors):
        if target.exists() or target.parent.is_symlink() or not target.parent.is_dir():
            parser.error("output targets must be absent beneath existing directories")

    command = [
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
        "--page",
        str(args.fixture),
        "--out",
        str(args.out),
        "--errors",
        str(args.errors),
    ]
    if args.override is not None:
        command.extend(("--override", str(args.override)))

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
    apply_limits()
    os.execve(str(args.python), command, environment)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
