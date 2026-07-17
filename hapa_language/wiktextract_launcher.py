"""Trusted, package-owned launcher for retained Wiktextract fixtures.

The launcher verifies the complete checkout inventory before importing any
checkout-owned executable code.  It then descriptor-copies every executable
or input byte into a new private stage, reconstructs the closed interpreter
and wheel environment, directly spawns the package boundary in a fresh
isolated interpreter, and releases a durable receipt only after postflight
verification and an exact non-destructive intention/commit transaction.

The trust boundary assumes this release-bound launcher process, its
interpreter, the standard library, and the operating-system process boundary
remain intact.  It prevents a caller from supplying or replacing an
application executor callback on the normal success path; it does not claim
resistance to arbitrary code execution inside the trusted launcher process.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import struct
import subprocess
import sys
import tarfile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import zipfile

from .constants import project_root
from .events import canonical_json
from .source_locks import load_source_lock_bundle
from .wiktextract_toolchain import (
    FULL_DUMP_FIXTURE_BINDING,
    NLTK_WORDS_BINDING,
    OVERRIDE_FIXTURE_BINDINGS,
    PAGE_FIXTURE_BINDINGS,
    WiktextractToolchainError,
    exact_supervised_golden_outputs,
    expected_sealed_environment,
    scan_no_follow_artifact_tree,
    validate_wiktextract_supervision_receipt,
    verify_wiktextract_execution_inputs,
)


RUNTIME_ARCHIVE = (
    "runtime/cpython-3.12.11+20250818-aarch64-apple-darwin-"
    "install_only_stripped.tar.gz"
)
RUNTIME_ARCHIVE_SHA256 = (
    "bbf0c85d09a8173e50d18a0198f14d1de91eab17a593ccf9445f214fb0555547"
)
RUNTIME_LOCK = "locks/runtime-requirements.lock"
RUNTIME_LOCK_SHA256 = (
    "99dfdc17e245efd41d442a8a3cf637dabd9551583d4128e9820b904000ba7b56"
)
EXPECTED_PYTHON_SHA256 = (
    "1699bf8aa705a8bb71613bef5cdd7d7c8c9d9a188a841f41679aa9b5830b8f60"
)
HARNESS_PATH = "harness/run_fixture.py"
SUPERVISOR_PATH = "harness/supervisor.py"
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
SANDBOX_PROFILE = "(version 1)(allow default)(deny network*)(deny process-fork)"
MAX_RUNTIME_EXPANDED_BYTES = 536_870_912
MAX_ATTESTATION_BYTES = 262_144
EXPECTED_RUNTIME_SYMLINKS: Mapping[str, str] = {
    "python/bin/2to3": "2to3-3.12",
    "python/bin/idle3": "idle3.12",
    "python/bin/pydoc3": "pydoc3.12",
    "python/bin/python": "python3.12",
    "python/bin/python3": "python3.12",
    "python/bin/python3-config": "python3.12-config",
    "python/lib/pkgconfig/python3-embed.pc": "python-3.12-embed.pc",
    "python/lib/pkgconfig/python3.pc": "python-3.12.pc",
    "python/share/man/man1/python3.1": "python3.12.1",
}
ALLOWED_NATIVE_WHEEL_TAGS = (
    "-cp312-cp312-macosx_11_0_arm64.whl",
    "-cp312-cp312-macosx_10_13_universal2.whl",
    "-cp36-abi3-macosx_11_0_arm64.whl",
)
REQUIREMENT = re.compile(
    r"^([A-Za-z0-9_.-]+)==([^\s]+) --hash=sha256:([0-9a-f]{64})$"
)
CHILD_REQUEST_SCHEMA = "hapa.language.wiktextract-fixture-child-request.v1"
CHILD_RESPONSE_SCHEMA = "hapa.language.wiktextract-fixture-child-response.v1"
MAX_CHILD_REQUEST_BYTES = 1_048_576
MAX_CHILD_RESPONSE_BYTES = 65_536
CHILD_WALL_DEADLINE_SECONDS = 360
BOUNDARY_CUSTODY_SCHEMA = "hapa.language.wiktextract-boundary-custody.v1"
BOUNDARY_CUSTODY_MANIFEST = "wiktextract-boundary-manifest.json"
BOUNDARY_CUSTODY_SIDECAR = "wiktextract-boundary-manifest.sha256"
BOUNDARY_CUSTODY_PATHS = (
    "hapa_language/wiktextract_launcher.py",
    "hapa_language/wiktextract_fixture_boundary.py",
    "hapa_language/wiktextract_supervisor.py",
)
RECEIPT_INTENT_SCHEMA = "hapa.language.wiktextract-receipt-intent.v1"
RECEIPT_COMMIT_SCHEMA = "hapa.language.wiktextract-receipt-commit.v1"
RECEIPT_INTENT_NAME = "receipt.intent.json"
RECEIPT_NAME = "receipt.json"
RECEIPT_COMMIT_NAME = "receipt.commit.json"
MAX_PUBLICATION_FILE_BYTES = 131_072


class WiktextractLaunchError(RuntimeError):
    """Typed failure at the trusted launcher boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise WiktextractLaunchError(code, message)


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(value: str, code: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        _fail(code, "archive path is invalid")
    relative = PurePosixPath(value)
    if relative.is_absolute() or any(
        part in ("", ".", "..") for part in relative.parts
    ):
        _fail(code, "archive path escapes the private stage")
    return relative


def _mkdir_private(path: Path) -> None:
    os.mkdir(str(path), 0o700)
    os.chmod(str(path), 0o700, follow_symlinks=False)
    observed = path.lstat()
    if not stat.S_ISDIR(observed.st_mode) or stat.S_IMODE(observed.st_mode) != 0o700:
        _fail("wiktextract_stage_creation_failed", "private directory mode differs")


def _ensure_private_directories(root: Path, relative_parent: PurePosixPath) -> None:
    current = root
    for part in relative_parent.parts:
        current = current / part
        try:
            observed = current.lstat()
        except FileNotFoundError:
            _mkdir_private(current)
            continue
        if (
            not stat.S_ISDIR(observed.st_mode)
            or stat.S_ISLNK(observed.st_mode)
            or stat.S_IMODE(observed.st_mode) != 0o700
        ):
            _fail("sealed_runtime_environment_not_proven", "stage directory is unsafe")


def _write_exclusive(path: Path, chunks: Iterable[bytes], *, executable: bool) -> Dict[str, Any]:
    mode = 0o700 if executable else 0o600
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = os.open(str(path), flags, mode)
    digest = hashlib.sha256()
    length = 0
    try:
        os.fchmod(descriptor, mode)
        for chunk in chunks:
            if not isinstance(chunk, bytes):
                _fail("sealed_runtime_environment_not_proven", "staged bytes are invalid")
            view = memoryview(chunk)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            digest.update(chunk)
            length += len(chunk)
        os.fsync(descriptor)
        observed = os.fstat(descriptor)
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_nlink != 1
            or stat.S_IMODE(observed.st_mode) != mode
            or observed.st_size != length
        ):
            _fail("sealed_runtime_environment_not_proven", "staged file facts differ")
    finally:
        os.close(descriptor)
    return {
        "bytes": length,
        "sha256": digest.hexdigest(),
        "mode": mode,
        "device": int(observed.st_dev),
        "inode": int(observed.st_ino),
        "links": int(observed.st_nlink),
        "mtime_ns": int(observed.st_mtime_ns),
        "ctime_ns": int(observed.st_ctime_ns),
    }


def _descriptor_copy(
    source: Path,
    destination: Path,
    expected: Mapping[str, Any],
) -> Dict[str, Any]:
    """Copy an already-scanned file while closing scan/open and open/path ABA."""

    try:
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode):
            _fail("wiktextract_descriptor_stage_failed", "source is not regular data")
        descriptor = os.open(
            str(source),
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError as exc:
        raise WiktextractLaunchError(
            "wiktextract_descriptor_stage_failed", "source cannot be opened safely"
        ) from exc
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            or opened.st_size != expected["bytes"]
        ):
            _fail("wiktextract_descriptor_stage_failed", "source changed before staging")

        def chunks() -> Iterable[bytes]:
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                yield chunk

        copied = _write_exclusive(destination, chunks(), executable=False)
        after = os.fstat(descriptor)
        path_after = source.lstat()
        stable_fields = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(opened, field) != getattr(after, field) for field in stable_fields) or (
            path_after.st_dev,
            path_after.st_ino,
        ) != (opened.st_dev, opened.st_ino):
            _fail("wiktextract_descriptor_stage_failed", "source changed during staging")
        if copied["bytes"] != expected["bytes"] or copied["sha256"] != expected["sha256"]:
            _fail("wiktextract_descriptor_stage_failed", "staged bytes differ")
        return {"path": destination, **copied}
    finally:
        os.close(descriptor)


def _sha256_descriptor(descriptor: int) -> str:
    digest = hashlib.sha256()
    os.lseek(descriptor, 0, os.SEEK_SET)
    while True:
        chunk = os.read(descriptor, 1024 * 1024)
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)


def _transport_value(value: Any) -> Any:
    """Convert the closed launcher context to a JSON transport value."""

    if isinstance(value, Path):
        return os.fspath(value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            _fail("wiktextract_fixture_child_failed", "child request keys differ")
        return {key: _transport_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_transport_value(item) for item in value]
    _fail("wiktextract_fixture_child_failed", "child request value differs")
    raise AssertionError


def _verify_private_file(record: Mapping[str, Any]) -> None:
    """Hash one staged file through a stable no-follow descriptor.

    Both descriptor snapshots must equal the recorded object facts and the
    pathname must still identify that same object after hashing.  The path is
    never reopened to obtain the content digest.
    """

    path = Path(record["path"])
    try:
        path_before = path.lstat()
        descriptor = os.open(
            str(path),
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError as exc:
        raise WiktextractLaunchError(
            "wiktextract_staged_postflight_failed", "staged input cannot be opened safely"
        ) from exc
    try:
        opened = os.fstat(descriptor)
        expected = (
            record["device"],
            record["inode"],
            record["mode"],
            record["links"],
            record["bytes"],
            record["mtime_ns"],
            record["ctime_ns"],
        )

        def facts(observed: os.stat_result) -> Tuple[int, ...]:
            return (
                int(observed.st_dev),
                int(observed.st_ino),
                stat.S_IMODE(observed.st_mode),
                int(observed.st_nlink),
                int(observed.st_size),
                int(observed.st_mtime_ns),
                int(observed.st_ctime_ns),
            )

        if (
            not stat.S_ISREG(opened.st_mode)
            or facts(path_before) != expected
            or facts(opened) != expected
        ):
            _fail("wiktextract_staged_postflight_failed", "staged input identity changed")
        observed_sha256 = _sha256_descriptor(descriptor)
        after = os.fstat(descriptor)
        path_after = path.lstat()
        if (
            observed_sha256 != record["sha256"]
            or facts(after) != expected
            or facts(path_after) != expected
            or (path_after.st_dev, path_after.st_ino)
            != (after.st_dev, after.st_ino)
        ):
            _fail("wiktextract_staged_postflight_failed", "staged input changed")
    except OSError as exc:
        raise WiktextractLaunchError(
            "wiktextract_staged_postflight_failed", "staged input postflight failed"
        ) from exc
    finally:
        os.close(descriptor)


def _runtime_extract(archive_path: Path, runtime_root: Path) -> None:
    total = 0
    names = set()
    symlinks: Dict[str, str] = {}
    descriptor = os.open(
        str(archive_path),
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
    )
    try:
        with os.fdopen(os.dup(descriptor), "rb") as handle:
            with tarfile.open(fileobj=handle, mode="r:gz") as archive:
                for member in archive:
                    relative = _safe_relative(
                        member.name.rstrip("/"), "sealed_runtime_environment_not_proven"
                    )
                    name = relative.as_posix()
                    if name in names or relative.parts[0] != "python":
                        _fail("sealed_runtime_environment_not_proven", "runtime archive closure differs")
                    names.add(name)
                    if member.isdir():
                        _ensure_private_directories(runtime_root, relative)
                        continue
                    if member.issym():
                        target = _safe_relative(
                            member.linkname, "sealed_runtime_environment_not_proven"
                        )
                        if len(target.parts) != 1:
                            _fail("sealed_runtime_environment_not_proven", "runtime link target differs")
                        symlinks[name] = member.linkname
                        _ensure_private_directories(runtime_root, relative.parent)
                        continue
                    if not member.isfile() or member.islnk():
                        _fail("sealed_runtime_environment_not_proven", "runtime archive node type differs")
                    total += int(member.size)
                    if total > MAX_RUNTIME_EXPANDED_BYTES:
                        _fail("sealed_runtime_environment_not_proven", "runtime archive exceeds cap")
                    _ensure_private_directories(runtime_root, relative.parent)
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        _fail("sealed_runtime_environment_not_proven", "runtime member is unreadable")

                    def chunks() -> Iterable[bytes]:
                        while True:
                            chunk = extracted.read(1024 * 1024)
                            if not chunk:
                                break
                            yield chunk

                    facts = _write_exclusive(
                        runtime_root.joinpath(*relative.parts),
                        chunks(),
                        executable=bool(member.mode & 0o111),
                    )
                    if facts["bytes"] != member.size:
                        _fail("sealed_runtime_environment_not_proven", "runtime member length differs")
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise WiktextractLaunchError(
            "sealed_runtime_environment_not_proven", "runtime archive cannot be proven"
        ) from exc
    finally:
        os.close(descriptor)
    if symlinks != dict(EXPECTED_RUNTIME_SYMLINKS):
        _fail("sealed_runtime_environment_not_proven", "runtime link inventory differs")


def _normalize_distribution(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _macho_arm64_layout_proven(raw: bytes) -> bool:
    """Prove that one native extension contains a bounded arm64 Mach-O slice."""

    arm64 = 0x0100000C
    if len(raw) < 8:
        return False
    magic = raw[:4]
    if magic == b"\xcf\xfa\xed\xfe":
        return struct.unpack_from("<I", raw, 4)[0] == arm64
    if magic not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        return False
    count = struct.unpack_from(">I", raw, 4)[0]
    width = 20 if magic == b"\xca\xfe\xba\xbe" else 32
    if count <= 0 or count > 16 or 8 + count * width > len(raw):
        return False
    proven = False
    for index in range(count):
        offset = 8 + index * width
        cpu_type = struct.unpack_from(">I", raw, offset)[0]
        if width == 20:
            slice_offset, slice_size = struct.unpack_from(">II", raw, offset + 8)
        else:
            slice_offset, slice_size = struct.unpack_from(">QQ", raw, offset + 8)
        if slice_size <= 0 or slice_offset + slice_size > len(raw):
            return False
        if cpu_type == arm64:
            proven = True
    return proven


def _parse_runtime_lock(raw: bytes) -> List[Dict[str, str]]:
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise WiktextractLaunchError(
            "sealed_runtime_environment_not_proven", "runtime lock encoding differs"
        ) from exc
    result = []
    for line in lines:
        match = REQUIREMENT.fullmatch(line)
        if match is None:
            _fail("sealed_runtime_environment_not_proven", "runtime lock grammar differs")
        result.append(
            {
                "name": _normalize_distribution(match.group(1)),
                "version": match.group(2),
                "sha256": match.group(3),
            }
        )
    if len(result) != 29 or len({row["name"] for row in result}) != 29:
        _fail("sealed_runtime_environment_not_proven", "runtime wheel closure differs")
    return result


def _wheel_extract(
    wheel_path: Path,
    site_packages: Path,
    expected_requirement: Mapping[str, str],
    occupied_files: set,
) -> Dict[str, str]:
    metadata_values: List[Tuple[str, str]] = []
    native = False
    try:
        with zipfile.ZipFile(str(wheel_path)) as archive:
            seen = set()
            for member in archive.infolist():
                relative = _safe_relative(
                    member.filename.rstrip("/"), "sealed_runtime_environment_not_proven"
                )
                name = relative.as_posix()
                if name in seen:
                    _fail("sealed_runtime_environment_not_proven", "wheel path is duplicated")
                seen.add(name)
                if relative.parts[0].endswith(".data"):
                    _fail("sealed_runtime_environment_not_proven", "wheel .data layout is unproven")
                mode = (member.external_attr >> 16) & 0xFFFF
                node_type = stat.S_IFMT(mode)
                directory = member.is_dir() or node_type == stat.S_IFDIR
                if directory:
                    _ensure_private_directories(site_packages, relative)
                    continue
                if node_type not in (0, stat.S_IFREG):
                    _fail("sealed_runtime_environment_not_proven", "wheel node type differs")
                if name in occupied_files:
                    _fail("sealed_runtime_environment_not_proven", "wheel file collision is unproven")
                occupied_files.add(name)
                if name.endswith((".so", ".dylib")):
                    native = True
                raw = archive.read(member)
                if name.endswith((".so", ".dylib")):
                    if (
                        not name.endswith(
                            (".cpython-312-darwin.so", ".abi3.so")
                        )
                        or not _macho_arm64_layout_proven(raw)
                    ):
                        _fail(
                            "sealed_runtime_environment_not_proven",
                            "native wheel payload is not a proven arm64 extension",
                        )
                _ensure_private_directories(site_packages, relative.parent)
                _write_exclusive(
                    site_packages.joinpath(*relative.parts), (raw,), executable=False
                )
                if name.endswith(".dist-info/METADATA"):
                    metadata = raw.decode("utf-8")
                    parsed_name = None
                    parsed_version = None
                    for line in metadata.splitlines():
                        if line.startswith("Name: ") and parsed_name is None:
                            parsed_name = _normalize_distribution(line[6:].strip())
                        elif line.startswith("Version: ") and parsed_version is None:
                            parsed_version = line[9:].strip()
                    if parsed_name is None or parsed_version is None:
                        _fail("sealed_runtime_environment_not_proven", "wheel metadata differs")
                    metadata_values.append((parsed_name, parsed_version))
    except (OSError, UnicodeError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, WiktextractLaunchError):
            raise
        raise WiktextractLaunchError(
            "sealed_runtime_environment_not_proven", "wheel layout cannot be proven"
        ) from exc
    if native and not wheel_path.name.endswith(ALLOWED_NATIVE_WHEEL_TAGS):
        _fail("sealed_runtime_environment_not_proven", "native wheel tag is unproven")
    expected = (expected_requirement["name"], expected_requirement["version"])
    if metadata_values != [expected]:
        _fail("sealed_runtime_environment_not_proven", "wheel distribution identity differs")
    return {"name": expected[0], "version": expected[1]}


def _environment_inventory(runtime_root: Path, site_packages: Path) -> Dict[str, Any]:
    rows = []
    for prefix, root in (("runtime", runtime_root), ("environment/site-packages", site_packages)):
        scan = scan_no_follow_artifact_tree(root)
        for relative, facts in sorted(scan["files"].items()):
            path = root.joinpath(*PurePosixPath(relative).parts)
            observed = path.lstat()
            if observed.st_nlink != 1 or stat.S_IMODE(observed.st_mode) not in (0o600, 0o700):
                _fail("sealed_runtime_environment_not_proven", "environment file facts differ")
            rows.append(
                {
                    "path": prefix + "/" + relative,
                    "bytes": facts["bytes"],
                    "sha256": facts["sha256"],
                    "mode": "%04o" % stat.S_IMODE(observed.st_mode),
                    "links": 1,
                }
            )
    return {
        "file_count": len(rows),
        "file_inventory_sha256": _sha256_bytes(canonical_json(rows).encode("utf-8")),
    }


def _attest_environment(
    python: Path,
    runtime_prefix: Path,
    site_packages: Path,
    working_directory: Path,
    home: Path,
    tmp: Path,
    distributions: Sequence[Mapping[str, str]],
    file_inventory: Mapping[str, Any],
) -> Dict[str, Any]:
    if _sha256_file(python) != EXPECTED_PYTHON_SHA256:
        _fail("sealed_runtime_environment_not_proven", "runtime executable digest differs")
    expected_distributions = sorted(
        ({"name": row["name"], "version": row["version"]} for row in distributions),
        key=lambda row: (row["name"], row["version"]),
    )
    program = (
        "import importlib.metadata as m,json,platform,sys,sysconfig;"
        "p=sys.argv[1];"
        "d=sorted([{'name':x.metadata['Name'].lower().replace('_','-'),'version':x.version} "
        "for x in m.distributions(path=[p])],key=lambda x:(x['name'],x['version']));"
        "print(json.dumps({'sys_executable':sys.executable,'sys_prefix':sys.prefix,"
        "'sys_base_prefix':sys.base_prefix,'sys_path':sys.path,'site_packages':p,"
        "'python_version':platform.python_version(),'implementation':platform.python_implementation(),"
        "'machine':platform.machine(),'soabi':sysconfig.get_config_var('SOABI'),"
        "'distributions':d},sort_keys=True,separators=(',',':')))"
    )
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
    }
    try:
        completed = subprocess.run(
            [str(SANDBOX_EXEC), "-p", SANDBOX_PROFILE, str(python), "-S", "-c", program, str(site_packages)],
            cwd=str(working_directory),
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise WiktextractLaunchError(
            "sealed_runtime_environment_not_proven", "runtime attestation failed"
        ) from exc
    if (
        completed.returncode != 0
        or len(completed.stdout) > MAX_ATTESTATION_BYTES
        or completed.stderr
    ):
        _fail("sealed_runtime_environment_not_proven", "runtime attestation did not close")
    try:
        observed = json.loads(completed.stdout)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise WiktextractLaunchError(
            "sealed_runtime_environment_not_proven", "runtime attestation is invalid"
        ) from exc
    expected_sys_path = [
        "",
        str(site_packages),
        str(runtime_prefix / "lib" / "python312.zip"),
        str(runtime_prefix / "lib" / "python3.12"),
        str(runtime_prefix / "lib" / "python3.12" / "lib-dynload"),
    ]
    if (
        observed.get("sys_executable") != str(python)
        or observed.get("sys_prefix") != str(runtime_prefix)
        or observed.get("sys_base_prefix") != str(runtime_prefix)
        or observed.get("sys_path") != expected_sys_path
        or observed.get("site_packages") != str(site_packages)
        or observed.get("python_version") != "3.12.11"
        or observed.get("implementation") != "CPython"
        or observed.get("machine") != "arm64"
        or observed.get("soabi") != "cpython-312-darwin"
        or observed.get("distributions") != expected_distributions
    ):
        _fail("sealed_runtime_environment_not_proven", "runtime identity or paths differ")
    distribution_digest = _sha256_bytes(
        canonical_json(expected_distributions).encode("utf-8")
    )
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
        "distributions": expected_distributions,
        "distribution_inventory_sha256": distribution_digest,
        "staged_file_count": file_inventory["file_count"],
        "staged_file_inventory_sha256": file_inventory["file_inventory_sha256"],
        "wheel_data_layout_present": False,
        "native_layout_proven": True,
        "runtime_archive_symlinks_omitted": True,
        "no_follow_post_execution_verified": True,
    }


def _remove_private_tree(path: Path) -> None:
    observed = path.lstat()
    if not stat.S_ISDIR(observed.st_mode) or stat.S_ISLNK(observed.st_mode):
        _fail("wiktextract_stage_cleanup_failed", "cleanup root is unsafe")
    for child in tuple(os.scandir(str(path))):
        child_path = Path(child.path)
        metadata = child.stat(follow_symlinks=False)
        if stat.S_ISDIR(metadata.st_mode):
            _remove_private_tree(child_path)
        elif stat.S_ISREG(metadata.st_mode):
            child_path.unlink()
        else:
            _fail("wiktextract_stage_cleanup_failed", "cleanup encountered an unsafe node")
    path.rmdir()


def _release_root() -> Path:
    packaged = Path(__file__).resolve().parent / "_assets" / "release"
    if packaged.is_dir() and not packaged.is_symlink():
        return packaged
    source = project_root() / "release"
    if source.is_dir() and not source.is_symlink():
        return source
    _fail("wiktextract_launcher_custody_unverified", "release custody is unavailable")
    raise AssertionError


def _verify_launcher_release_custody() -> Dict[str, str]:
    root = _release_root()
    manifest_path = root / BOUNDARY_CUSTODY_MANIFEST
    sidecar_path = root / BOUNDARY_CUSTODY_SIDECAR
    try:
        raw = manifest_path.read_bytes()
        sidecar = sidecar_path.read_text(encoding="ascii").split()[0]
        value = json.loads(raw)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise WiktextractLaunchError(
            "wiktextract_launcher_custody_unverified", "release manifest is unavailable"
        ) from exc
    if _sha256_bytes(raw) != sidecar:
        _fail("wiktextract_launcher_custody_unverified", "release manifest sidecar differs")
    package_root = Path(__file__).resolve(strict=True).parent
    required: Dict[str, Path] = {
        "hapa_language/wiktextract_launcher.py": Path(__file__).resolve(strict=True),
        "hapa_language/wiktextract_fixture_boundary.py": (
            package_root / "wiktextract_fixture_boundary.py"
        ).resolve(strict=True),
        "hapa_language/wiktextract_supervisor.py": (
            package_root / "wiktextract_supervisor.py"
        ).resolve(strict=True),
    }
    if (
        not isinstance(value, Mapping)
        or set(value)
        != {"schema_version", "authority_scope", "historical_release_packet", "artifacts"}
        or value.get("schema_version") != BOUNDARY_CUSTODY_SCHEMA
        or value.get("authority_scope")
        != "current_application_package_wiktextract_executable_boundary"
        or value.get("historical_release_packet")
        != "manifest.json_is_dated_evidence_only_not_executable_custody"
        or not isinstance(value.get("artifacts"), list)
    ):
        _fail(
            "wiktextract_launcher_custody_unverified",
            "current boundary custody manifest differs",
        )
    rows = {
        row.get("path"): row
        for row in value["artifacts"]
        if isinstance(row, Mapping)
        and set(row) == {"path", "sha256", "authority"}
        and row.get("authority") == "current_executable_boundary"
    }
    digests = {relative: _sha256_file(path) for relative, path in required.items()}
    if tuple(sorted(rows)) != tuple(sorted(BOUNDARY_CUSTODY_PATHS)) or set(rows) != set(
        required
    ) or any(
        rows[relative].get("sha256") != digest
        for relative, digest in digests.items()
    ):
        _fail(
            "wiktextract_launcher_custody_unverified",
            "trusted execution boundary is not release-bound",
        )
    return digests


def _require_expected_sealed_environment(
    observed: Mapping[str, Any], *, phase: str
) -> None:
    if observed != expected_sealed_environment():
        _fail(
            "sealed_runtime_environment_not_proven",
            "sealed runtime environment differs during %s" % phase,
        )


def _validate_supervision_receipt(receipt: Mapping[str, Any]) -> None:
    try:
        validate_wiktextract_supervision_receipt(receipt)
    except WiktextractToolchainError as exc:
        raise WiktextractLaunchError(
            "wiktextract_supervision_receipt_invalid",
            "supervision receipt failed internal validation",
        ) from exc


def _output_file_facts(observed: os.stat_result) -> Tuple[int, ...]:
    return (
        int(observed.st_dev),
        int(observed.st_ino),
        int(observed.st_mode),
        int(observed.st_nlink),
        int(observed.st_size),
        int(observed.st_mtime_ns),
        int(observed.st_ctime_ns),
    )


def _output_directory_identity(observed: os.stat_result) -> Tuple[int, ...]:
    return (
        int(observed.st_dev),
        int(observed.st_ino),
        int(stat.S_IFMT(observed.st_mode)),
        int(stat.S_IMODE(observed.st_mode)),
    )


def _verify_claimed_output_descriptor(
    descriptor: int,
    *,
    directory_descriptor: int,
    row: Mapping[str, Any],
    expected_facts: Optional[Tuple[int, ...]] = None,
) -> Tuple[int, ...]:
    name = row["filename"]
    before = os.fstat(descriptor)
    path_before = os.stat(
        name, dir_fd=directory_descriptor, follow_symlinks=False
    )
    facts = _output_file_facts(before)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or stat.S_IMODE(before.st_mode) != 0o600
        or before.st_size != row["bytes"]
        or _output_file_facts(path_before) != facts
        or (expected_facts is not None and facts != expected_facts)
    ):
        _fail(
            "wiktextract_output_binding_failed",
            "claimed output file facts differ",
        )
    digest = _sha256_descriptor(descriptor)
    after = os.fstat(descriptor)
    path_after = os.stat(
        name, dir_fd=directory_descriptor, follow_symlinks=False
    )
    if (
        digest != row["sha256"]
        or _output_file_facts(after) != facts
        or _output_file_facts(path_after) != facts
        or (path_after.st_dev, path_after.st_ino)
        != (after.st_dev, after.st_ino)
    ):
        _fail(
            "wiktextract_output_binding_failed",
            "claimed output changed during descriptor verification",
        )
    return facts


def _receipt_binding(observed: os.stat_result, digest: str) -> Dict[str, Any]:
    return {
        "device": int(observed.st_dev),
        "inode": int(observed.st_ino),
        "mode": stat.S_IMODE(observed.st_mode),
        "links": int(observed.st_nlink),
        "bytes": int(observed.st_size),
        "sha256": digest,
    }


def _publication_raw(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _read_descriptor_bytes(descriptor: int) -> bytes:
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: List[bytes] = []
    length = 0
    while True:
        chunk = os.read(descriptor, 65_536)
        if not chunk:
            return b"".join(chunks)
        length += len(chunk)
        if length > MAX_PUBLICATION_FILE_BYTES:
            _fail(
                "wiktextract_receipt_not_committed",
                "publication control file exceeds its closed cap",
            )
        chunks.append(chunk)


def _read_stable_publication_value_at(
    directory_descriptor: int, name: str
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    try:
        descriptor = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            dir_fd=directory_descriptor,
        )
    except OSError as exc:
        raise WiktextractLaunchError(
            "wiktextract_receipt_not_committed",
            "publication control file is unavailable",
        ) from exc
    try:
        before = os.fstat(descriptor)
        path_before = os.stat(
            name, dir_fd=directory_descriptor, follow_symlinks=False
        )
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size > MAX_PUBLICATION_FILE_BYTES
            or _output_file_facts(path_before) != _output_file_facts(before)
        ):
            _fail(
                "wiktextract_receipt_not_committed",
                "publication control file facts differ",
            )
        raw = _read_descriptor_bytes(descriptor)
        after = os.fstat(descriptor)
        path_after = os.stat(
            name, dir_fd=directory_descriptor, follow_symlinks=False
        )
        if (
            len(raw) != before.st_size
            or _output_file_facts(after) != _output_file_facts(before)
            or _output_file_facts(path_after) != _output_file_facts(before)
        ):
            _fail(
                "wiktextract_receipt_not_committed",
                "publication control file changed during verification",
            )
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise WiktextractLaunchError(
                "wiktextract_receipt_not_committed",
                "publication control file is invalid",
            ) from exc
        if not isinstance(value, dict):
            _fail(
                "wiktextract_receipt_not_committed",
                "publication control value is invalid",
            )
        return value, _receipt_binding(after, _sha256_bytes(raw))
    finally:
        os.close(descriptor)


def _write_publication_value_at(
    directory_descriptor: int, name: str, value: Mapping[str, Any]
) -> Dict[str, Any]:
    """Create and durably bind one final-name control file without cleanup.

    A partial, replaced, or fsync-indeterminate object is retained for recovery.
    This function never unlinks or renames a pathname, so it cannot delete a
    racing occupant after a separate identity check.
    """

    raw = _publication_raw(value)
    if (
        not name
        or PurePosixPath(name).name != name
        or len(raw) > MAX_PUBLICATION_FILE_BYTES
    ):
        _fail(
            "wiktextract_receipt_publication_indeterminate",
            "publication control file is outside its closed contract",
        )
    descriptor: Optional[int] = None
    try:
        descriptor = os.open(
            name,
            os.O_RDWR
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0),
            0o600,
            dir_fd=directory_descriptor,
        )
        os.fchmod(descriptor, 0o600)
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("publication write made no progress")
            view = view[written:]
        os.fsync(descriptor)
        before = os.fstat(descriptor)
        path_before = os.stat(
            name, dir_fd=directory_descriptor, follow_symlinks=False
        )
        digest = _sha256_descriptor(descriptor)
        after = os.fstat(descriptor)
        path_after = os.stat(
            name, dir_fd=directory_descriptor, follow_symlinks=False
        )
        binding = _receipt_binding(after, digest)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size != len(raw)
            or digest != _sha256_bytes(raw)
            or _output_file_facts(path_before) != _output_file_facts(before)
            or _output_file_facts(after) != _output_file_facts(before)
            or _output_file_facts(path_after) != _output_file_facts(before)
            or binding["links"] != 1
        ):
            _fail(
                "wiktextract_receipt_publication_indeterminate",
                "publication control file changed before durability",
            )
        os.fsync(directory_descriptor)
        observed_value, observed_binding = _read_stable_publication_value_at(
            directory_descriptor, name
        )
        if observed_value != dict(value) or observed_binding != binding:
            _fail(
                "wiktextract_receipt_publication_indeterminate",
                "publication control file changed after durability",
            )
        return binding
    except WiktextractLaunchError:
        raise
    except Exception as exc:
        raise WiktextractLaunchError(
            "wiktextract_receipt_publication_indeterminate",
            "publication was retained for non-destructive recovery",
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _binding_row(name: str, binding: Mapping[str, Any]) -> Dict[str, Any]:
    return {"filename": name, **dict(binding)}


def _directory_binding(identity: Tuple[int, ...]) -> Dict[str, int]:
    return {
        "device": identity[0],
        "inode": identity[1],
        "file_type": identity[2],
        "mode": identity[3],
    }


def _bound_output_row(
    row: Mapping[str, Any], facts: Tuple[int, ...]
) -> Dict[str, Any]:
    return {
        **dict(row),
        "device": facts[0],
        "inode": facts[1],
        "mode": stat.S_IMODE(facts[2]),
        "links": facts[3],
    }


def _verify_committed_publication_at(
    directory_descriptor: int,
    *,
    receipt: Mapping[str, Any],
    expected_outputs: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    authority = [dict(row) for row in expected_outputs]
    expected_names = {row["filename"] for row in authority} | {
        RECEIPT_INTENT_NAME,
        RECEIPT_NAME,
        RECEIPT_COMMIT_NAME,
    }
    if set(os.listdir(directory_descriptor)) != expected_names:
        _fail(
            "wiktextract_receipt_not_committed",
            "committed publication directory is not closed",
        )
    directory_observed = os.fstat(directory_descriptor)
    directory_identity = _output_directory_identity(directory_observed)
    if (
        not stat.S_ISDIR(directory_observed.st_mode)
        or stat.S_IMODE(directory_observed.st_mode) != 0o700
    ):
        _fail(
            "wiktextract_receipt_not_committed",
            "committed publication directory facts differ",
        )

    intent, intent_binding = _read_stable_publication_value_at(
        directory_descriptor, RECEIPT_INTENT_NAME
    )
    observed_receipt, receipt_binding = _read_stable_publication_value_at(
        directory_descriptor, RECEIPT_NAME
    )
    commit, _ = _read_stable_publication_value_at(
        directory_descriptor, RECEIPT_COMMIT_NAME
    )
    if observed_receipt != dict(receipt):
        _fail(
            "wiktextract_receipt_not_committed",
            "public receipt differs from the expected supervision receipt",
        )
    _validate_supervision_receipt(observed_receipt)
    receipt_raw = _publication_raw(receipt)
    if (
        set(intent)
        != {
            "schema_version",
            "transaction_id",
            "state",
            "receipt",
            "outputs",
            "actionability",
        }
        or intent.get("schema_version") != RECEIPT_INTENT_SCHEMA
        or not isinstance(intent.get("transaction_id"), str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", intent["transaction_id"])
        is None
        or intent.get("state") != "prepared"
        or intent.get("receipt")
        != {
            "filename": RECEIPT_NAME,
            "bytes": len(receipt_raw),
            "sha256": _sha256_bytes(receipt_raw),
        }
        or intent.get("outputs") != authority
        or intent.get("actionability")
        != "not_actionable_without_exact_commit_and_reverification"
    ):
        _fail(
            "wiktextract_receipt_not_committed",
            "receipt intention differs",
        )

    if (
        set(commit)
        != {
            "schema_version",
            "transaction_id",
            "state",
            "directory",
            "intent",
            "receipt",
            "outputs",
            "actionability",
        }
        or commit.get("schema_version") != RECEIPT_COMMIT_SCHEMA
        or commit.get("transaction_id") != intent["transaction_id"]
        or commit.get("state") != "committed"
        or commit.get("directory") != _directory_binding(directory_identity)
        or commit.get("intent")
        != _binding_row(RECEIPT_INTENT_NAME, intent_binding)
        or commit.get("receipt") != _binding_row(RECEIPT_NAME, receipt_binding)
        or commit.get("actionability")
        != "exact_intent_receipt_outputs_directory_and_commit_reverified"
        or not isinstance(commit.get("outputs"), list)
        or [
            {
                key: row.get(key)
                for key in ("role", "filename", "bytes", "sha256")
            }
            for row in commit["outputs"]
        ]
        != authority
    ):
        _fail(
            "wiktextract_receipt_not_committed",
            "receipt commit differs",
        )

    observed_outputs: List[Dict[str, Any]] = []
    for row in authority:
        descriptor = os.open(
            row["filename"],
            os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            dir_fd=directory_descriptor,
        )
        try:
            facts = _verify_claimed_output_descriptor(
                descriptor,
                directory_descriptor=directory_descriptor,
                row=row,
            )
            observed_outputs.append(_bound_output_row(row, facts))
        finally:
            os.close(descriptor)
    if commit["outputs"] != observed_outputs:
        _fail(
            "wiktextract_receipt_not_committed",
            "committed output bindings differ",
        )
    return {
        "schema_version": RECEIPT_COMMIT_SCHEMA,
        "transaction_id": intent["transaction_id"],
        "state": "committed",
        "intent_path": RECEIPT_INTENT_NAME,
        "receipt_path": RECEIPT_NAME,
        "commit_path": RECEIPT_COMMIT_NAME,
        "commit_sha256": _sha256_bytes(_publication_raw(commit)),
    }


def recover_verified_launch_receipt(
    output_root: Path,
    *,
    receipt: Mapping[str, Any],
    expected_outputs: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Re-establish durability and verify one exact non-destructive commit."""

    output = Path(output_root)
    descriptor: Optional[int] = None
    try:
        path_before = output.lstat()
        descriptor = os.open(
            str(output),
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
        )
        opened = os.fstat(descriptor)
        identity = _output_directory_identity(opened)
        if (
            _output_directory_identity(path_before) != identity
            or not stat.S_ISDIR(opened.st_mode)
            or stat.S_IMODE(opened.st_mode) != 0o700
        ):
            _fail(
                "wiktextract_receipt_not_committed",
                "publication directory identity differs",
            )
        first = _verify_committed_publication_at(
            descriptor, receipt=receipt, expected_outputs=expected_outputs
        )
        os.fsync(descriptor)
        second = _verify_committed_publication_at(
            descriptor, receipt=receipt, expected_outputs=expected_outputs
        )
        if first != second or _output_directory_identity(output.lstat()) != identity:
            _fail(
                "wiktextract_receipt_not_committed",
                "publication changed across recovery durability barrier",
            )
        return second
    except WiktextractLaunchError:
        raise
    except Exception as exc:
        raise WiktextractLaunchError(
            "wiktextract_receipt_not_committed",
            "publication recovery failed closed",
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _validate_and_publish_receipt(
    path: Path,
    receipt: Mapping[str, Any],
    *,
    output_root: Path,
    expected_outputs: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Bind every receipt output claim to the exact retained filesystem bytes."""

    _validate_supervision_receipt(receipt)
    output = Path(output_root)
    if path != output / RECEIPT_NAME:
        _fail(
            "wiktextract_output_binding_failed",
            "receipt path is outside the verified output root",
        )
    authority = [dict(row) for row in expected_outputs]
    claims = receipt.get("outputs")
    if receipt.get("outcome") == "success":
        if claims != authority:
            _fail(
                "wiktextract_output_binding_failed",
                "receipt output claims differ from exact authority",
            )
    elif claims != []:
        _fail(
            "wiktextract_output_binding_failed",
            "failed receipt retained output claims",
        )
    claims = list(claims)
    required_fields = {"role", "filename", "bytes", "sha256"}
    names: List[str] = []
    for row in claims:
        if (
            not isinstance(row, Mapping)
            or set(row) != required_fields
            or not isinstance(row["role"], str)
            or not isinstance(row["filename"], str)
            or not row["filename"]
            or PurePosixPath(row["filename"]).name != row["filename"]
            or not isinstance(row["bytes"], int)
            or isinstance(row["bytes"], bool)
            or row["bytes"] < 0
            or not isinstance(row["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
        ):
            _fail(
                "wiktextract_output_binding_failed",
                "receipt output claim is malformed",
            )
        names.append(row["filename"])
    if len(names) != len(set(names)):
        _fail(
            "wiktextract_output_binding_failed", "receipt output names are duplicated"
        )
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        _fail(
            "wiktextract_output_binding_failed",
            "required no-follow directory operations are unavailable",
        )

    directory_descriptor = None
    opened_files: List[Tuple[int, Mapping[str, Any], Tuple[int, ...]]] = []
    try:
        path_before = output.lstat()
        directory_descriptor = os.open(
            str(output),
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
        )
        directory_opened = os.fstat(directory_descriptor)
        directory_identity = _output_directory_identity(directory_opened)
        if (
            not stat.S_ISDIR(directory_opened.st_mode)
            or stat.S_IMODE(directory_opened.st_mode) != 0o700
            or _output_directory_identity(path_before) != directory_identity
            or set(os.listdir(directory_descriptor)) != set(names)
        ):
            _fail(
                "wiktextract_output_binding_failed",
                "output directory closure differs",
            )
        for row in claims:
            descriptor = os.open(
                row["filename"],
                os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                dir_fd=directory_descriptor,
            )
            try:
                facts = _verify_claimed_output_descriptor(
                    descriptor,
                    directory_descriptor=directory_descriptor,
                    row=row,
                )
            except Exception:
                os.close(descriptor)
                raise
            opened_files.append((descriptor, row, facts))
        if set(os.listdir(directory_descriptor)) != set(names):
            _fail(
                "wiktextract_output_binding_failed",
                "output directory changed before receipt publication",
            )
        if _output_directory_identity(output.lstat()) != directory_identity:
            _fail(
                "wiktextract_output_binding_failed",
                "output directory pathname identity changed",
            )
        for descriptor, row, facts in opened_files:
            _verify_claimed_output_descriptor(
                descriptor,
                directory_descriptor=directory_descriptor,
                row=row,
                expected_facts=facts,
            )
        receipt_raw = _publication_raw(receipt)
        transaction_id = "sha256:%s" % _sha256_bytes(
            canonical_json(
                {
                    "nonce": secrets.token_hex(32),
                    "receipt_sha256": _sha256_bytes(receipt_raw),
                    "outputs": authority,
                }
            ).encode("utf-8")
        )
        intent = {
            "schema_version": RECEIPT_INTENT_SCHEMA,
            "transaction_id": transaction_id,
            "state": "prepared",
            "receipt": {
                "filename": RECEIPT_NAME,
                "bytes": len(receipt_raw),
                "sha256": _sha256_bytes(receipt_raw),
            },
            "outputs": authority,
            "actionability": "not_actionable_without_exact_commit_and_reverification",
        }
        intent_binding = _write_publication_value_at(
            directory_descriptor, RECEIPT_INTENT_NAME, intent
        )
        if set(os.listdir(directory_descriptor)) != set(names) | {
            RECEIPT_INTENT_NAME
        }:
            _fail(
                "wiktextract_output_binding_failed",
                "output directory changed during receipt intention",
            )
        for descriptor, row, facts in opened_files:
            _verify_claimed_output_descriptor(
                descriptor,
                directory_descriptor=directory_descriptor,
                row=row,
                expected_facts=facts,
            )
        receipt_binding = _write_publication_value_at(
            directory_descriptor, RECEIPT_NAME, receipt
        )
        if set(os.listdir(directory_descriptor)) != set(names) | {
            RECEIPT_INTENT_NAME,
            RECEIPT_NAME,
        }:
            _fail(
                "wiktextract_output_binding_failed",
                "output directory changed during receipt publication",
            )
        output_bindings = [
            _bound_output_row(row, facts) for _, row, facts in opened_files
        ]
        commit = {
            "schema_version": RECEIPT_COMMIT_SCHEMA,
            "transaction_id": transaction_id,
            "state": "committed",
            "directory": _directory_binding(directory_identity),
            "intent": _binding_row(RECEIPT_INTENT_NAME, intent_binding),
            "receipt": _binding_row(RECEIPT_NAME, receipt_binding),
            "outputs": output_bindings,
            "actionability": (
                "exact_intent_receipt_outputs_directory_and_commit_reverified"
            ),
        }
        _write_publication_value_at(
            directory_descriptor, RECEIPT_COMMIT_NAME, commit
        )
        publication = _verify_committed_publication_at(
            directory_descriptor,
            receipt=receipt,
            expected_outputs=authority,
        )
        os.fsync(directory_descriptor)
        repeated = _verify_committed_publication_at(
            directory_descriptor,
            receipt=receipt,
            expected_outputs=authority,
        )
        if publication != repeated:
            _fail(
                "wiktextract_receipt_not_committed",
                "publication changed across final durability barrier",
            )
        if _output_directory_identity(output.lstat()) != directory_identity:
            _fail(
                "wiktextract_receipt_not_committed",
                "publication directory pathname changed",
            )
        for descriptor, row, facts in opened_files:
            _verify_claimed_output_descriptor(
                descriptor,
                directory_descriptor=directory_descriptor,
                row=row,
                expected_facts=facts,
            )
        return publication
    except WiktextractLaunchError:
        raise
    except Exception as exc:
        raise WiktextractLaunchError(
            "wiktextract_output_binding_failed",
            "output binding failed without removing publication state",
        ) from exc
    finally:
        for descriptor, _, _ in opened_files:
            os.close(descriptor)
        if directory_descriptor is not None:
            os.close(directory_descriptor)


def _finalize_verified_launch_receipt(
    path: Path,
    receipt: Mapping[str, Any],
    *,
    pre_environment: Mapping[str, Any],
    post_environment: Mapping[str, Any],
    output_root: Path,
    expected_outputs: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Gate publication on both exact environments and the complete receipt."""

    _require_expected_sealed_environment(
        pre_environment, phase="pre-execution attestation"
    )
    _require_expected_sealed_environment(
        post_environment, phase="post-execution attestation"
    )
    if pre_environment != post_environment:
        _fail("sealed_runtime_environment_not_proven", "sealed environment changed")
    return _validate_and_publish_receipt(
        path,
        receipt,
        output_root=output_root,
        expected_outputs=expected_outputs,
    )


def launch_fixture(
    *,
    toolchain_root: Path,
    workspace: Path,
    edition: str,
    full_dump: bool = False,
) -> Dict[str, Any]:
    """Execute one exact retained fixture through a direct fresh-process boundary."""

    release_digests = _verify_launcher_release_custody()
    root = Path(os.path.abspath(os.fspath(Path(toolchain_root))))
    requested_workspace = Path(workspace)
    if (
        not requested_workspace.is_absolute()
        or requested_workspace != Path(os.path.abspath(os.fspath(requested_workspace)))
        or requested_workspace.exists()
        or requested_workspace.is_symlink()
        or requested_workspace.parent.resolve(strict=True) != requested_workspace.parent
    ):
        _fail("wiktextract_workspace_unsafe", "workspace must be an absent canonical absolute path")
    if edition not in PAGE_FIXTURE_BINDINGS or (full_dump and edition != "en"):
        _fail("wiktextract_fixture_binding", "fixture edition or path is invalid")

    source_locks = load_source_lock_bundle()
    manifest_pin = source_locks["wiktextract"]["artifact_inventory"]["manifest_sha256"]
    fixture_binding = FULL_DUMP_FIXTURE_BINDING if full_dump else PAGE_FIXTURE_BINDINGS[edition]
    fixture = root.joinpath(*PurePosixPath(fixture_binding["path"]).parts)
    override_binding = None if full_dump else OVERRIDE_FIXTURE_BINDINGS.get(edition)
    override = (
        root.joinpath(*PurePosixPath(override_binding["path"]).parts)
        if override_binding is not None
        else None
    )
    try:
        input_verification = verify_wiktextract_execution_inputs(
            root,
            expected_manifest_sha256=manifest_pin,
            edition=edition,
            fixture=fixture,
            override=override,
            full_dump=full_dump,
            nltk_data=root / "nltk-data",
        )
        scan = scan_no_follow_artifact_tree(
            root, capture_paths=("manifest.json", RUNTIME_LOCK)
        )
    except WiktextractToolchainError as exc:
        raise WiktextractLaunchError(exc.code, exc.message) from exc
    manifest_raw = scan["captured"].get("manifest.json")
    if manifest_raw is None or _sha256_bytes(manifest_raw) != manifest_pin:
        _fail("wiktextract_inventory_manifest_tamper", "manifest pin changed after verification")
    manifest = json.loads(manifest_raw)
    entries = {row["path"]: row for row in manifest["entries"]}
    required_static = (HARNESS_PATH, SUPERVISOR_PATH, RUNTIME_ARCHIVE, RUNTIME_LOCK, NLTK_WORDS_BINDING["path"])
    for relative in required_static:
        if relative not in entries or relative not in scan["files"]:
            _fail("wiktextract_inventory_artifact_missing", "required staged artifact is missing")
    if entries[RUNTIME_ARCHIVE]["sha256"] != RUNTIME_ARCHIVE_SHA256 or entries[RUNTIME_LOCK]["sha256"] != RUNTIME_LOCK_SHA256:
        _fail("sealed_runtime_environment_not_proven", "runtime closure differs")

    created = False
    completed = False
    publication_started = False
    try:
        _mkdir_private(requested_workspace)
        created = True
        stage = requested_workspace / ".sealed-stage"
        output = requested_workspace / "output"
        home = requested_workspace / "home"
        tmp = requested_workspace / "tmp"
        working_directory = requested_workspace / "cwd"
        for directory in (stage, output, home, tmp, working_directory):
            _mkdir_private(directory)
        for relative in (
            "artifacts",
            "wheels",
            "harness",
            "inputs",
            "inputs/fixture",
            "inputs/override",
            "inputs/nltk-data",
            "inputs/nltk-data/corpora",
            "runtime",
            "environment",
            "environment/site-packages",
        ):
            _ensure_private_directories(stage, PurePosixPath(relative))

        copy_records = []

        def stage_artifact(relative: str, destination: Path) -> Dict[str, Any]:
            row = entries[relative]
            record = _descriptor_copy(root.joinpath(*PurePosixPath(relative).parts), destination, row)
            copy_records.append(record)
            return record

        harness_record = stage_artifact(HARNESS_PATH, stage / "harness" / "run_fixture.py")
        supervisor_record = stage_artifact(SUPERVISOR_PATH, stage / "harness" / "supervisor.py")
        runtime_record = stage_artifact(RUNTIME_ARCHIVE, stage / "artifacts" / "runtime.tar.gz")
        lock_record = stage_artifact(RUNTIME_LOCK, stage / "artifacts" / "runtime-requirements.lock")
        words_record = stage_artifact(
            NLTK_WORDS_BINDING["path"], stage / "inputs" / "nltk-data" / "corpora" / "words.zip"
        )
        fixture_record = stage_artifact(
            fixture_binding["path"], stage / "inputs" / "fixture" / fixture.name
        )
        staged_override = None
        if override_binding is not None:
            override_record = stage_artifact(
                override_binding["path"], stage / "inputs" / "override" / override.name
            )
            staged_override = override_record["path"]

        requirements = _parse_runtime_lock(Path(lock_record["path"]).read_bytes())
        wheel_entries = {
            row["sha256"]: row
            for row in manifest["entries"]
            if row.get("role") == "wheel"
        }
        staged_wheels = []
        for requirement in requirements:
            row = wheel_entries.get(requirement["sha256"])
            if row is None or not row["path"].startswith("wheelhouse/"):
                _fail("sealed_runtime_environment_not_proven", "locked wheel is unavailable")
            destination = stage / "wheels" / PurePosixPath(row["path"]).name
            stage_artifact(row["path"], destination)
            staged_wheels.append((destination, requirement))

        runtime_root = stage / "runtime"
        _runtime_extract(Path(runtime_record["path"]), runtime_root)
        runtime_prefix = runtime_root / "python"
        python = runtime_prefix / "bin" / "python3.12"
        site_packages = stage / "environment" / "site-packages"
        occupied_files: set = set()
        distributions = [
            _wheel_extract(path, site_packages, requirement, occupied_files)
            for path, requirement in staged_wheels
        ]
        environment_inventory = _environment_inventory(runtime_root, site_packages)
        sealed_environment = _attest_environment(
            python,
            runtime_prefix,
            site_packages,
            working_directory,
            home,
            tmp,
            distributions,
            environment_inventory,
        )
        _require_expected_sealed_environment(
            sealed_environment, phase="pre-execution attestation"
        )
        context = {
            "workspace": requested_workspace,
            "stage_root": stage,
            "toolchain_root": root,
            "manifest_sha256": manifest_pin,
            "source_fixture": fixture,
            "source_override": override,
            "python": python,
            "site_packages": site_packages,
            "working_directory": working_directory,
            "home": home,
            "tmp": tmp,
            "output": output,
            "nltk_data": stage / "inputs" / "nltk-data",
            "fixture": Path(fixture_record["path"]),
            "override": staged_override,
            "edition": edition,
            "full_dump": full_dump,
            "input_verification": input_verification,
            "expected_outputs": exact_supervised_golden_outputs(edition, full_dump=full_dump),
            "runtime": {
                "python_sha256": EXPECTED_PYTHON_SHA256,
                "harness_sha256": release_digests[
                    "hapa_language/wiktextract_fixture_boundary.py"
                ],
                "supervisor_sha256": release_digests[
                    "hapa_language/wiktextract_supervisor.py"
                ],
                "launcher_sha256": release_digests[
                    "hapa_language/wiktextract_launcher.py"
                ],
            },
            "sealed_environment": sealed_environment,
        }
        child_request = {
            "schema_version": CHILD_REQUEST_SCHEMA,
            "context": _transport_value(context),
        }
        child_request_raw = canonical_json(child_request).encode("utf-8")
        if len(child_request_raw) > MAX_CHILD_REQUEST_BYTES:
            _fail(
                "wiktextract_fixture_child_failed",
                "child request exceeds its closed cap",
            )
        package_parent = Path(__file__).resolve(strict=True).parent.parent
        interpreter = Path(sys.executable).resolve(strict=True)
        child_environment = {
            "HOME": str(home),
            "TMPDIR": str(tmp),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "PYTHONHASHSEED": "0",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        child_bootstrap = (
            "import sys; "
            "sys.path.insert(0, sys.argv[1]); "
            "from hapa_language.wiktextract_fixture_boundary import child_main; "
            "raise SystemExit(child_main())"
        )
        try:
            child = subprocess.run(
                [
                    str(interpreter),
                    "-I",
                    "-c",
                    child_bootstrap,
                    str(package_parent),
                ],
                cwd=str(working_directory),
                env=child_environment,
                input=child_request_raw,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=CHILD_WALL_DEADLINE_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WiktextractLaunchError(
                "wiktextract_fixture_child_failed",
                "trusted fixture child could not close",
            ) from exc
        if (
            child.returncode != 0
            or len(child.stdout) > MAX_CHILD_RESPONSE_BYTES
            or len(child.stderr) > 4096
            or child.stderr
        ):
            _fail(
                "wiktextract_fixture_child_failed",
                "trusted fixture child failed closed",
            )
        try:
            child_response = json.loads(child.stdout)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise WiktextractLaunchError(
                "wiktextract_fixture_child_failed",
                "trusted fixture child response is invalid",
            ) from exc
        if (
            not isinstance(child_response, Mapping)
            or set(child_response) != {"schema_version", "receipt"}
            or child_response["schema_version"] != CHILD_RESPONSE_SCHEMA
            or not isinstance(child_response["receipt"], Mapping)
        ):
            _fail(
                "wiktextract_fixture_child_failed",
                "trusted fixture child response differs",
            )
        receipt = dict(child_response["receipt"])

        try:
            postflight = verify_wiktextract_execution_inputs(
                root,
                expected_manifest_sha256=manifest_pin,
                edition=edition,
                fixture=fixture,
                override=override,
                full_dump=full_dump,
                nltk_data=root / "nltk-data",
            )
        except WiktextractToolchainError as exc:
            raise WiktextractLaunchError(
                "wiktextract_checkout_postflight_failed", exc.message
            ) from exc
        if postflight != input_verification:
            _fail("wiktextract_checkout_postflight_failed", "checkout identity changed")
        for record in copy_records:
            _verify_private_file(record)
        post_environment_inventory = _environment_inventory(runtime_root, site_packages)
        if post_environment_inventory != environment_inventory:
            _fail("sealed_runtime_environment_not_proven", "sealed environment changed during execution")
        post_sealed_environment = _attest_environment(
            python,
            runtime_prefix,
            site_packages,
            working_directory,
            home,
            tmp,
            distributions,
            post_environment_inventory,
        )
        _require_expected_sealed_environment(
            post_sealed_environment, phase="post-execution attestation"
        )
        if post_sealed_environment != sealed_environment:
            _fail("sealed_runtime_environment_not_proven", "sealed environment changed")
        for ephemeral in (stage, home, tmp, working_directory):
            _remove_private_tree(ephemeral)
        receipt_path = output / RECEIPT_NAME
        publication_started = True
        publication = _finalize_verified_launch_receipt(
            receipt_path,
            receipt,
            pre_environment=sealed_environment,
            post_environment=post_sealed_environment,
            output_root=output,
            expected_outputs=context["expected_outputs"],
        )
        completed = True
        return {
            "ok": receipt["outcome"] == "success",
            "outcome": receipt["outcome"],
            "receipt": receipt,
            "receipt_path": receipt_path,
            "output_root": output,
            "publication": publication,
        }
    except WiktextractLaunchError:
        raise
    except Exception as exc:
        raise WiktextractLaunchError(
            "wiktextract_staged_execution_failed", "staged execution failed closed"
        ) from exc
    finally:
        if created and not completed and not publication_started:
            try:
                if requested_workspace.exists():
                    _remove_private_tree(requested_workspace)
            except Exception as cleanup_exc:
                raise WiktextractLaunchError(
                    "wiktextract_stage_cleanup_failed", "failed launch cleanup did not close"
                ) from cleanup_exc


def _absolute(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("must be an absolute path")
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one exact retained Wiktextract fixture through the trusted launcher"
    )
    parser.add_argument("--toolchain-root", required=True, type=_absolute)
    parser.add_argument("--workspace", required=True, type=_absolute)
    parser.add_argument("--edition", required=True, choices=tuple(PAGE_FIXTURE_BINDINGS))
    parser.add_argument("--full-dump", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = launch_fixture(
            toolchain_root=args.toolchain_root,
            workspace=args.workspace,
            edition=args.edition,
            full_dump=args.full_dump,
        )
    except WiktextractLaunchError as exc:
        print(
            json.dumps(
                {"ok": False, "code": exc.code, "message": exc.message},
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 70
    print(
        json.dumps(
            {
                "ok": result["ok"],
                "outcome": result["outcome"],
                "receipt_path": str(result["receipt_path"]),
                "output_root": str(result["output_root"]),
            },
            sort_keys=True,
        )
    )
    return 0 if result["ok"] else 70


if __name__ == "__main__":
    raise SystemExit(main())
