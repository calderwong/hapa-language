"""Locked, restart-safe acquisition for the six Wiktionary dump members.

This module owns transport and byte custody only.  It accepts no caller URL,
mirror, ``latest`` alias, filename, or destination path.  Production members
come exclusively from the committed 20260701 source lock.  Verified transport
bytes remain non-queryable, unextracted, unbacked-up, and ineligible for Cards.
"""

from __future__ import annotations

import bz2
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
import xml.parsers.expat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from .events import canonical_json
from .exclusive_publication import (
    confirm_recoverable_publication,
    inspect_recoverable_publication,
)
from .source_locks import CORE_LANGUAGES, SourceLockError, load_source_lock_bundle
from .wikidict_current_refresh import _important_usage_capacity


SOURCE_LOCK_ID = "source-lock:wiktionary:core-six:20260701"
SNAPSHOT_DATE = "20260701"
LANGUAGES = tuple(CORE_LANGUAGES)
EXPECTED_EDITION_COUNT = 6
EXPECTED_MEMBER_COUNT = 18
EXPECTED_XML_TOTAL_BYTES = 2_161_677_694
EXPECTED_METADATA_TOTAL_BYTES = 169_059
EXPECTED_TOTAL_BYTES = 2_161_846_753
DEFAULT_CHUNK_BYTES = 1024 * 1024
MAX_CHUNK_BYTES = 8 * 1024 * 1024
DEFAULT_STEP_BYTES = 64 * 1024 * 1024
MAX_RECEIPT_BYTES = 2 * 1024 * 1024
CAPACITY_TTL_SECONDS = 300
NETWORK_NONE = "none"
NETWORK_EXACT_WIKIMEDIA = "allow_exact_locked_wikimedia_https"

MEMBER_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-member.v2"
PARTIAL_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-partial.v2"
QUARANTINE_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-quarantine.v2"
RELATION_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-relation.v2"
INVENTORY_SCHEMA = "hapa.language.wiktionary-acquisition-inventory.v2"
COHORT_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-cohort.v2"
FIXTURE_MEMBER_RECEIPT_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-member.v1"
)
FIXTURE_PARTIAL_RECEIPT_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-partial.v1"
)
FIXTURE_QUARANTINE_RECEIPT_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-quarantine.v1"
)
FIXTURE_RELATION_RECEIPT_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-relation.v1"
)
FIXTURE_INVENTORY_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-inventory.v1"
)
FIXTURE_COHORT_RECEIPT_SCHEMA = (
    "hapa.language.wiktionary-acquisition-fixture-cohort.v1"
)
CAPACITY_SCHEMA = "hapa.language.wiktionary-acquisition-capacity.v1"
STATUS_SCHEMA = "hapa.language.wiktionary-acquisition-status.v3"
READINESS_SCHEMA = "hapa.language.wiktionary-production-readiness.v2"

SHA1_RE = __import__("re").compile(r"[0-9a-f]{40}\Z")
SHA256_RE = __import__("re").compile(r"[0-9a-f]{64}\Z")
SAFE_MEMBER_RE = re.compile(
    r"wiktionary:[a-z]{2}:20260701:(?:dumpstatus|sha1sums|pages-articles)\Z"
)
ROLES = ("dumpstatus_json", "publisher_sha1_manifest", "pages_articles_xml_bz2")
MAX_XML_EXPANDED_BYTES = 137_438_953_472
LOCK_SHA256 = "a8d0ecaf424ab7ea2485aa4b8f759e53820c652920d3a830b9d45fb5d539320d"
SOURCE_LOCK_SCHEMA = "hapa.language.source-lock.v1"
FIXTURE_SOURCE_LOCK_SCHEMA = "hapa.language.wiktionary-synthetic-fixture-lock.v1"
FIXTURE_SOURCE_LOCK_ID = "fixture-lock:wiktionary:core-six:synthetic-v1"
FIXTURE_LOCK_SHA256 = hashlib.sha256(
    FIXTURE_SOURCE_LOCK_ID.encode("utf-8")
).hexdigest()

_MANAGED_DIRECTORIES = (
    "partials",
    "objects",
    "receipts",
    "inventories",
    "quarantine",
    "locks",
    "cohorts",
    "capacity-receipts",
)


class WiktionaryAcquisitionError(RuntimeError):
    """Stable failure at the locked acquisition boundary."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _failure_code(error: BaseException) -> str:
    value = getattr(error, "code", None)
    return str(value) if isinstance(value, str) and value else type(error).__name__


def _raise_cleanup_failure(
    code: str,
    message: str,
    original: BaseException,
    cleanup: BaseException,
) -> None:
    error = WiktionaryAcquisitionError(
        code,
        "%s; original_error=%s; cleanup_error=%s"
        % (message, _failure_code(original), _failure_code(cleanup)),
        503,
    )
    error.original_error_code = _failure_code(original)  # type: ignore[attr-defined]
    error.cleanup_evidence = {  # type: ignore[attr-defined]
        "status": "failed",
        "cleanup_error": _failure_code(cleanup),
    }
    raise error from original


def _strict_unlink_staging(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise WiktionaryAcquisitionError(
            "staging_cleanup_failed",
            "Wiktionary staging file was not removed",
            503,
        ) from exc
    if path.exists() or path.is_symlink():
        _fail("staging_cleanup_incomplete", "Wiktionary staging file remains", 503)


def _path_identity(path: Path, *, kind: str) -> Tuple[int, int]:
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise WiktionaryAcquisitionError(
            "publication_ownership_missing",
            "%s path is unavailable" % kind,
            503,
        ) from exc
    expected_mode = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
    if stat.S_ISLNK(details.st_mode) or not expected_mode(details.st_mode):
        _fail(
            "publication_ownership_unsafe",
            "%s path is not a real owned object" % kind,
            503,
        )
    return (int(details.st_dev), int(details.st_ino))


def _require_path_identity(
    path: Path,
    expected: Tuple[int, int],
    *,
    kind: str,
    code: str,
) -> None:
    if _path_identity(path, kind=kind) != expected:
        _fail(
            code,
            "%s path identity differs from this attempt" % kind,
            503,
        )


def _fail(code: str, message: str, status: int = 400) -> None:
    raise WiktionaryAcquisitionError(code, message, status)


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _digest_json({key: item for key, item in value.items() if key != "receipt_sha256"})


def _render_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def _safe_validator(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 512
        and all(0x20 <= ord(character) <= 0x7E for character in value)
    )


def _identity(value: os.stat_result) -> Tuple[int, int]:
    return int(value.st_dev), int(value.st_ino)


def _stable_file_facts(value: os.stat_result) -> Tuple[int, ...]:
    return (
        int(value.st_dev),
        int(value.st_ino),
        int(value.st_mode),
        int(value.st_nlink),
        int(value.st_uid),
        int(value.st_size),
        int(value.st_mtime_ns),
        int(value.st_ctime_ns),
    )


def _validate_private_directory_details(details: os.stat_result) -> None:
    if (
        not stat.S_ISDIR(details.st_mode)
        or stat.S_IMODE(details.st_mode) != 0o700
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail(
            "unsafe_managed_path",
            "managed directory must be real, owner-held, and mode 0700",
            503,
        )


def _open_private_directory(path: Path) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise WiktionaryAcquisitionError(
            "unsafe_managed_path",
            "managed directory is unsafe or unavailable",
            503,
        ) from exc
    try:
        details = os.fstat(descriptor)
        _validate_private_directory_details(details)
        path_details = path.lstat()
        if stat.S_ISLNK(path_details.st_mode) or _identity(path_details) != _identity(details):
            _fail(
                "managed_path_replaced",
                "managed directory identity changed during access",
                503,
            )
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _revalidate_directory(path: Path, descriptor: int, before: os.stat_result) -> None:
    after = os.fstat(descriptor)
    _validate_private_directory_details(after)
    try:
        path_details = path.lstat()
    except FileNotFoundError:
        _fail(
            "managed_path_replaced",
            "managed directory disappeared during access",
            503,
        )
    if (
        _identity(before) != _identity(after)
        or _identity(after) != _identity(path_details)
        or stat.S_ISLNK(path_details.st_mode)
    ):
        _fail(
            "managed_path_replaced",
            "managed directory identity changed during access",
            503,
        )


def _revalidate_regular(path: Path, descriptor: int, before: os.stat_result) -> None:
    after = os.fstat(descriptor)
    try:
        path_details = path.lstat()
    except FileNotFoundError:
        _fail(
            "managed_file_replaced",
            "managed file disappeared during access",
            503,
        )
    if (
        _stable_file_facts(before) != _stable_file_facts(after)
        or _identity(after) != _identity(path_details)
        or stat.S_ISLNK(path_details.st_mode)
    ):
        _fail(
            "managed_file_replaced",
            "managed file identity or contents changed during access",
            503,
        )


def _canonical_state_root(value: Union[str, Path], *, create: bool) -> Path:
    raw = os.path.abspath(os.fspath(Path(value).expanduser()))
    if raw == os.path.sep:
        _fail("unsafe_state_root", "state root cannot be the filesystem root", 503)
    requested = Path(raw)
    try:
        details = requested.lstat()
    except FileNotFoundError:
        details = None
    if details is not None and stat.S_ISLNK(details.st_mode):
        _fail("unsafe_state_root", "state root cannot be a symbolic link", 503)
    path = Path(os.path.realpath(str(requested.parent))) / requested.name
    if create and details is None:
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
        os.chmod(str(path), 0o700)
    try:
        details = path.lstat()
    except FileNotFoundError:
        _fail("state_root_missing", "state root does not exist", 503)
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or stat.S_IMODE(details.st_mode) != 0o700
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail(
            "unsafe_state_root",
            "state root must be a real owner-held mode-0700 directory",
            503,
        )
    descriptor = _open_private_directory(path)
    os.close(descriptor)
    return path


def _private_directory(path: Path, *, create: bool) -> bool:
    try:
        details = path.lstat()
    except FileNotFoundError:
        if not create:
            return False
        parent = _open_private_directory(path.parent)
        before = os.fstat(parent)
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent)
            os.chmod(path.name, 0o700, dir_fd=parent, follow_symlinks=False)
            _revalidate_directory(path.parent, parent, before)
        finally:
            os.close(parent)
        details = path.lstat()
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or stat.S_IMODE(details.st_mode) != 0o700
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail(
            "unsafe_managed_path",
            "managed path must be a real owner-held mode-0700 directory",
            503,
        )
    descriptor = _open_private_directory(path)
    os.close(descriptor)
    return True


def _ensure_tree(root: Path, relatives: Sequence[str]) -> None:
    _private_directory(root, create=True)
    for relative in relatives:
        current = root
        for part in Path(relative).parts:
            if part in {"", ".", ".."}:
                _fail("unsafe_managed_path", "managed path component is invalid", 503)
            current = current / part
            _private_directory(current, create=True)


def _open_regular(path: Path, flags: int, mode: int = 0o600) -> int:
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    parent = _open_private_directory(path.parent)
    parent_before = os.fstat(parent)
    try:
        descriptor = os.open(path.name, flags, mode, dir_fd=parent)
    except FileExistsError:
        os.close(parent)
        raise
    except OSError as exc:
        os.close(parent)
        raise WiktionaryAcquisitionError(
            "unsafe_managed_file", "managed file is unsafe or unavailable", 503
        ) from exc
    try:
        details = os.fstat(descriptor)
        relative = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or stat.S_IMODE(details.st_mode) != 0o600
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
            or _identity(details) != _identity(relative)
        ):
            _fail(
                "unsafe_managed_file",
                "managed file must be owner-held, mode 0600, regular, and single-link",
                503,
            )
        _revalidate_directory(path.parent, parent, parent_before)
    except Exception:
        os.close(descriptor)
        os.close(parent)
        raise
    os.close(parent)
    return descriptor


def _write_all(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            _fail("write_failed", "managed write made no progress", 503)
        view = view[written:]


def _fsync_receipt_file(descriptor: int) -> None:
    os.fsync(descriptor)


def _fsync_receipt_directory(path: Path) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = os.open(str(path), flags)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISDIR(details.st_mode):
            _fail("unsafe_managed_path", "receipt parent is not a real directory", 503)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_exclusive(
    path: Path, value: Mapping[str, Any]
) -> Tuple[int, int]:
    encoded = (canonical_json(value) + "\n").encode("utf-8")
    if len(encoded) > MAX_RECEIPT_BYTES:
        _fail("receipt_oversize", "receipt exceeds its closed byte ceiling", 503)
    temporary = path.parent / (".receipt-stage-" + uuid.uuid4().hex)
    descriptor = -1
    identity: Optional[Tuple[int, int]] = None
    published = False
    try:
        descriptor = _open_regular(
            temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL
        )
        opened = os.fstat(descriptor)
        identity = _identity(opened)
        _write_all(descriptor, encoded)
        _fsync_receipt_file(descriptor)
        total, _sha1, sha256 = _hash_descriptor(descriptor, DEFAULT_CHUNK_BYTES)
        if total != len(encoded) or sha256 != hashlib.sha256(encoded).hexdigest():
            _fail(
                "receipt_stage_verification_failed",
                "durable receipt stage differs from the canonical record",
                503,
            )
        stage_details = os.fstat(descriptor)
        _revalidate_regular(temporary, descriptor, stage_details)
        os.close(descriptor)
        descriptor = -1
        os.link(str(temporary), str(path), follow_symlinks=False)
        published = True
        final = path.lstat()
        if identity != _identity(final):
            _fail(
                "receipt_publication_identity_drift",
                "published receipt identity differs from its durable stage",
                503,
            )
        _fsync_receipt_directory(path.parent)
        temporary.unlink()
        _fsync_receipt_directory(path.parent)
        final_descriptor = _open_regular(path, os.O_RDONLY)
        try:
            final_details = os.fstat(final_descriptor)
            total, _sha1, sha256 = _hash_descriptor(
                final_descriptor, DEFAULT_CHUNK_BYTES
            )
            if total != len(encoded) or sha256 != hashlib.sha256(encoded).hexdigest():
                _fail(
                    "receipt_publication_failed",
                    "published receipt bytes differ from the canonical record",
                    503,
                )
            _revalidate_regular(path, final_descriptor, final_details)
        finally:
            os.close(final_descriptor)
        assert identity is not None
        return identity
    except BaseException as original:
        cleanup_error: Optional[BaseException] = None
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except BaseException as cleanup:
                cleanup_error = cleanup
            descriptor = -1
        for candidate, attempt_owned in (
            (path, published),
            (temporary, True),
        ):
            if not attempt_owned:
                continue
            try:
                details = candidate.lstat()
            except FileNotFoundError:
                continue
            try:
                if identity != _identity(details):
                    _fail(
                        "receipt_publication_cleanup_refused",
                        "receipt cleanup identity differs from this attempt",
                        503,
                    )
                candidate.unlink()
                if candidate.exists() or candidate.is_symlink():
                    _fail(
                        "receipt_publication_cleanup_incomplete",
                        "attempt-owned receipt path remains",
                        503,
                    )
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
        try:
            _fsync_receipt_directory(path.parent)
        except BaseException as cleanup:
            if cleanup_error is None:
                cleanup_error = cleanup
        if cleanup_error is not None:
            _raise_cleanup_failure(
                "receipt_publication_cleanup_failed",
                "exclusive receipt publication did not roll back exactly",
                original,
                cleanup_error,
            )
        raise


def _guarded_replace(source: Path, target: Path) -> None:
    source_parent = _open_private_directory(source.parent)
    target_parent = (
        source_parent
        if source.parent == target.parent
        else _open_private_directory(target.parent)
    )
    source_parent_before = os.fstat(source_parent)
    target_parent_before = os.fstat(target_parent)
    try:
        source_details = os.stat(
            source.name, dir_fd=source_parent, follow_symlinks=False
        )
        if stat.S_ISLNK(source_details.st_mode):
            _fail("unsafe_managed_file", "replacement source cannot be a symlink", 503)
        try:
            target_details = os.stat(
                target.name, dir_fd=target_parent, follow_symlinks=False
            )
        except FileNotFoundError:
            target_details = None
        if target_details is not None and stat.S_ISLNK(target_details.st_mode):
            _fail("unsafe_managed_file", "replacement target cannot be a symlink", 503)
        os.replace(
            source.name,
            target.name,
            src_dir_fd=source_parent,
            dst_dir_fd=target_parent,
        )
        published = os.stat(
            target.name, dir_fd=target_parent, follow_symlinks=False
        )
        if _identity(published) != _identity(source_details):
            _fail(
                "managed_file_replaced",
                "published file identity differs from the staged file",
                503,
            )
        _revalidate_directory(source.parent, source_parent, source_parent_before)
        if target_parent is not source_parent:
            _revalidate_directory(target.parent, target_parent, target_parent_before)
    finally:
        if target_parent is not source_parent:
            os.close(target_parent)
        os.close(source_parent)


def _guarded_unlink(path: Path, *, missing_ok: bool = False) -> None:
    parent = _open_private_directory(path.parent)
    before = os.fstat(parent)
    try:
        try:
            details = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if missing_ok:
                return
            raise
        if stat.S_ISLNK(details.st_mode):
            _fail("unsafe_managed_file", "managed symlink cannot be unlinked implicitly", 503)
        os.unlink(path.name, dir_fd=parent)
        _revalidate_directory(path.parent, parent, before)
    finally:
        os.close(parent)


def _write_json_replace(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.parent / (".incoming-" + uuid.uuid4().hex)
    _write_json_exclusive(temporary, value)
    _guarded_replace(temporary, path)


def _read_json(path: Path) -> Dict[str, Any]:
    descriptor: Optional[int] = None
    details: Optional[os.stat_result] = None
    publication = None
    try:
        recovery_details = path.lstat()
    except OSError:
        recovery_details = None
    try:
        if (
            recovery_details is not None
            and stat.S_ISREG(recovery_details.st_mode)
            and recovery_details.st_nlink == 1
        ):
            descriptor = _open_regular(path, os.O_RDONLY)
            details = os.fstat(descriptor)
            if details.st_size > MAX_RECEIPT_BYTES:
                _fail("receipt_invalid", "managed receipt is oversized", 503)
            chunks: List[bytes] = []
            remaining = MAX_RECEIPT_BYTES + 1
            while remaining > 0:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            if len(raw) > MAX_RECEIPT_BYTES:
                _fail("receipt_invalid", "managed receipt is oversized", 503)
        else:
            def publication_fail(code: str, message: str) -> None:
                _fail(code, message, 503)

            publication = inspect_recoverable_publication(
                path,
                stage_prefix=".receipt-stage-",
                maximum_bytes=MAX_RECEIPT_BYTES,
                fail=publication_fail,
                unsafe_code="unsafe_managed_file",
                tamper_code="receipt_publication_tampered",
                oversize_code="receipt_invalid",
            )
            raw = publication.raw

        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise WiktionaryAcquisitionError(
                "receipt_invalid", "managed receipt does not verify", 503
            ) from exc
        if not isinstance(value, dict) or (canonical_json(value) + "\n").encode("utf-8") != raw:
            _fail("receipt_invalid", "managed receipt is not canonical", 503)
        if descriptor is not None:
            assert details is not None
            _revalidate_regular(path, descriptor, details)
        if publication is not None:
            confirm_recoverable_publication(
                publication,
                stage_prefix=".receipt-stage-",
                fail=publication_fail,
                unsafe_code="unsafe_managed_file",
                tamper_code="receipt_publication_tampered",
            )
        return value
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _hash_descriptor(
    descriptor: int,
    chunk_bytes: int,
    progress: Optional[Callable[[bool], None]] = None,
) -> Tuple[int, str, str]:
    before = os.fstat(descriptor)
    os.lseek(descriptor, 0, os.SEEK_SET)
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    total = 0
    if progress is not None:
        progress(False)
    while True:
        chunk = os.read(descriptor, chunk_bytes)
        if not chunk:
            break
        total += len(chunk)
        sha1.update(chunk)
        sha256.update(chunk)
        if progress is not None:
            progress(False)
    after = os.fstat(descriptor)
    if _stable_file_facts(before) != _stable_file_facts(after):
        _fail(
            "managed_file_replaced",
            "managed file contents changed while hashing",
            503,
        )
    return total, sha1.hexdigest(), sha256.hexdigest()


@dataclass(frozen=True)
class WiktionaryMemberSpec:
    member_id: str
    language: str
    source_edition: str
    filename: str
    source_url: str
    expected_bytes: int
    role: str
    source_lock_sha256: str
    relation_id: str
    xml_filename: str
    xml_source_url: str
    xml_expected_bytes: int
    publisher_sha1: str
    dumpstatus_job: str
    source_lock_id: str
    source_lock_schema: str
    expected_sha256: Optional[str] = None
    synthetic_fixture: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "member_id": self.member_id,
            "language": self.language,
            "source_edition": self.source_edition,
            "filename": self.filename,
            "source_url": self.source_url,
            "expected_bytes": self.expected_bytes,
            "role": self.role,
            "publisher_sha1": self.publisher_sha1,
            "expected_sha256": self.expected_sha256,
            "source_lock_sha256": self.source_lock_sha256,
            "source_lock_id": self.source_lock_id,
            "source_lock_schema": self.source_lock_schema,
            "relation_id": self.relation_id,
            "xml_filename": self.xml_filename,
            "xml_source_url": self.xml_source_url,
            "xml_expected_bytes": self.xml_expected_bytes,
            "dumpstatus_job": self.dumpstatus_job,
            "synthetic_fixture": self.synthetic_fixture,
        }

    def validate(self) -> None:
        if self.language not in LANGUAGES:
            _fail("member_spec_invalid", "member language is outside the core six")
        if (
            not isinstance(self.expected_bytes, int)
            or isinstance(self.expected_bytes, bool)
            or not 0 < self.expected_bytes <= 8 * 1024 * 1024 * 1024
            or self.role not in ROLES
            or SHA1_RE.fullmatch(self.publisher_sha1) is None
            or SHA256_RE.fullmatch(self.source_lock_sha256) is None
            or not isinstance(self.xml_expected_bytes, int)
            or isinstance(self.xml_expected_bytes, bool)
            or not 0 < self.xml_expected_bytes <= 8 * 1024 * 1024 * 1024
            or "/" in self.filename
            or self.filename in {"", ".", ".."}
        ):
            _fail("member_spec_invalid", "member byte, checksum, or filename pin is invalid")
        if self.synthetic_fixture:
            metadata = self.role != "pages_articles_xml_bz2"
            if (
                self.source_lock_id != FIXTURE_SOURCE_LOCK_ID
                or self.source_lock_schema != FIXTURE_SOURCE_LOCK_SCHEMA
                or self.source_lock_sha256 != FIXTURE_LOCK_SHA256
                or not self.source_url.startswith("fixture://")
                or not self.xml_source_url.startswith("fixture://")
                or metadata != (self.expected_sha256 is not None)
                or metadata
                and SHA256_RE.fullmatch(str(self.expected_sha256)) is None
                or not metadata
                and self.expected_sha256 is not None
            ):
                _fail("member_spec_invalid", "synthetic members require fixture URLs")
            return
        xml_filename = "%s-%s-pages-articles.xml.bz2" % (self.source_edition, SNAPSHOT_DATE)
        base = "https://dumps.wikimedia.org/%s/%s" % (self.source_edition, SNAPSHOT_DATE)
        xml_url = "%s/%s" % (base, xml_filename)
        suffix = {
            "dumpstatus_json": "dumpstatus",
            "publisher_sha1_manifest": "sha1sums",
            "pages_articles_xml_bz2": "pages-articles",
        }[self.role]
        expected_filename = {
            "dumpstatus_json": "dumpstatus.json",
            "publisher_sha1_manifest": "%s-%s-sha1sums.txt" % (self.source_edition, SNAPSHOT_DATE),
            "pages_articles_xml_bz2": xml_filename,
        }[self.role]
        expected_url = "%s/%s" % (base, expected_filename)
        metadata = self.role != "pages_articles_xml_bz2"
        if (
            SAFE_MEMBER_RE.fullmatch(self.member_id) is None
            or self.member_id
            != "wiktionary:%s:%s:%s" % (self.language, SNAPSHOT_DATE, suffix)
            or self.relation_id
            != "wiktionary:%s:%s:pages-articles" % (self.language, SNAPSHOT_DATE)
            or self.filename != expected_filename
            or self.source_url != expected_url
            or "/latest/" in self.source_url
            or self.xml_filename != xml_filename
            or self.xml_source_url != xml_url
            or self.xml_expected_bytes <= 0
            or self.dumpstatus_job
            != ("articlesdumprecombine" if self.language in {"en", "zh"} else "articlesdump")
            or self.source_lock_id != SOURCE_LOCK_ID
            or self.source_lock_schema != SOURCE_LOCK_SCHEMA
            or self.source_lock_sha256 != LOCK_SHA256
            or metadata != (self.expected_sha256 is not None)
            or metadata and SHA256_RE.fullmatch(str(self.expected_sha256)) is None
            or not metadata and self.expected_sha256 is not None
        ):
            _fail("member_spec_invalid", "production member differs from the exact committed lock")


class StrictHTTPSResponse:
    def __init__(self, response: Any) -> None:
        self._response = response
        self.url = response.geturl()
        self.status = int(getattr(response, "status", response.getcode()))
        self.headers = response.headers

    def read(self, size: int) -> bytes:
        return self._response.read(size)

    def close(self) -> None:
        self._response.close()


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        _fail("redirect_refused", "redirects are forbidden for locked acquisition", 409)


class StrictHTTPSTransport:
    """HTTPS GET transport with exact byte-range resume and no redirects."""

    def __init__(self, timeout_seconds: int = 60) -> None:
        if (
            not isinstance(timeout_seconds, int)
            or isinstance(timeout_seconds, bool)
            or not 1 <= timeout_seconds <= 600
        ):
            _fail("transport_invalid", "transport timeout is invalid")
        self.timeout_seconds = timeout_seconds
        self._opener = urllib.request.build_opener(_RejectRedirects())

    def open(
        self,
        url: str,
        offset: int,
        validators: Optional[Mapping[str, str]] = None,
    ) -> StrictHTTPSResponse:
        if not url.startswith("https://dumps.wikimedia.org/") or "/latest/" in url:
            _fail("transport_url_invalid", "transport URL is outside the exact lock", 409)
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept-Encoding": "identity",
                "User-Agent": "Hapa-Language/0.1 locked-wiktionary-acquisition",
            },
        )
        if offset:
            request.add_header("Range", "bytes=%d-" % offset)
            if not isinstance(validators, Mapping):
                _fail("resume_validator_missing", "resume requires pinned validators", 409)
            etag = validators.get("etag")
            modified = validators.get("last_modified")
            if not _safe_validator(etag) or not _safe_validator(modified):
                _fail("resume_validator_invalid", "resume validators are invalid", 409)
            request.add_header("If-Range", str(etag))
        try:
            response = self._opener.open(request, timeout=self.timeout_seconds)
        except WiktionaryAcquisitionError:
            raise
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise WiktionaryAcquisitionError(
                "fetch_failed", "exact locked HTTPS fetch failed", 503
            ) from exc
        return StrictHTTPSResponse(response)


def _semantic_validation_claim(spec: WiktionaryMemberSpec) -> Dict[str, Any]:
    return {
        "role": spec.role,
        "raw_bytes_retained": True,
        "locked_length_verified": True,
        "locked_sha256_verified": spec.expected_sha256 is not None,
        "relation_revalidated_offline": False,
        "xml_stream_integrity_verified": spec.role == "pages_articles_xml_bz2",
    }


def _transport_validators_valid(spec: WiktionaryMemberSpec, value: Any) -> bool:
    if spec.role != "pages_articles_xml_bz2":
        return value is None
    return (
        isinstance(value, Mapping)
        and set(value) == {"etag", "last_modified"}
        and _safe_validator(value.get("etag"))
        and _safe_validator(value.get("last_modified"))
    )


def _read_descriptor_exact(descriptor: int, expected_bytes: int) -> bytes:
    if expected_bytes > MAX_RECEIPT_BYTES:
        _fail("metadata_oversize", "publisher metadata exceeds its closed bound", 409)
    before = os.fstat(descriptor)
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: List[bytes] = []
    remaining = expected_bytes + 1
    while remaining > 0:
        chunk = os.read(descriptor, min(65536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    raw = b"".join(chunks)
    after = os.fstat(descriptor)
    if _stable_file_facts(before) != _stable_file_facts(after):
        _fail(
            "managed_file_replaced",
            "managed metadata changed while validating",
            503,
        )
    if len(raw) != expected_bytes:
        _fail("metadata_length_mismatch", "publisher metadata length drifted", 409)
    return raw


def _validate_dumpstatus_payload(spec: WiktionaryMemberSpec, raw: bytes) -> Dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise WiktionaryAcquisitionError(
            "dumpstatus_invalid", "raw dumpstatus JSON is invalid", 409
        ) from exc
    jobs = value.get("jobs") if isinstance(value, Mapping) else None
    if not isinstance(jobs, Mapping):
        _fail("dumpstatus_invalid", "raw dumpstatus jobs are unavailable", 409)
    expected_hits: List[Tuple[str, Mapping[str, Any]]] = []
    for job_name, job in jobs.items():
        files = job.get("files") if isinstance(job, Mapping) else None
        if not isinstance(files, Mapping):
            continue
        record = files.get(spec.xml_filename)
        if isinstance(record, Mapping):
            expected_hits.append((str(job_name), record))
    if len(expected_hits) != 1 or expected_hits[0][0] != spec.dumpstatus_job:
        _fail(
            "dumpstatus_relation_conflict",
            "XML must appear exactly once under its locked dumpstatus job",
            409,
        )
    job = jobs.get(spec.dumpstatus_job)
    record = expected_hits[0][1]
    relative = "/%s/%s/%s" % (spec.source_edition, SNAPSHOT_DATE, spec.xml_filename)
    expected_record_url = spec.xml_source_url if spec.synthetic_fixture else relative
    if (
        not isinstance(job, Mapping)
        or job.get("status") != "done"
        or record.get("size") != spec.xml_expected_bytes
        or record.get("sha1") != spec.publisher_sha1
        or record.get("url") != expected_record_url
        or "?" in relative
        or "#" in relative
        or ".." in relative.split("/")
        or not spec.synthetic_fixture
        and "https://dumps.wikimedia.org" + relative != spec.xml_source_url
    ):
        _fail(
            "dumpstatus_relation_invalid",
            "raw dumpstatus does not bind the exact XML relation",
            409,
        )
    return {
        "job": spec.dumpstatus_job,
        "status": "done",
        "filename": spec.xml_filename,
        "url": spec.xml_source_url,
        "bytes": spec.xml_expected_bytes,
        "publisher_sha1": spec.publisher_sha1,
    }


def _validate_sha1_manifest_payload(
    spec: WiktionaryMemberSpec, raw: bytes
) -> Dict[str, Any]:
    try:
        text = raw.decode("ascii")
    except UnicodeError as exc:
        raise WiktionaryAcquisitionError(
            "sha1_manifest_invalid", "raw SHA-1 manifest is not ASCII", 409
        ) from exc
    hits: List[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{40})[ \t]+\*?([^\s]+)", line)
        if match is None:
            continue
        if match.group(2) == spec.xml_filename:
            hits.append(match.group(1))
    if hits != [spec.publisher_sha1]:
        _fail(
            "sha1_manifest_relation_invalid",
            "raw SHA-1 manifest must contain one exact XML target",
            409,
        )
    return {"filename": spec.xml_filename, "publisher_sha1": hits[0]}


def _validate_metadata_descriptor(
    spec: WiktionaryMemberSpec, descriptor: int
) -> Dict[str, Any]:
    raw = _read_descriptor_exact(descriptor, spec.expected_bytes)
    if hashlib.sha256(raw).hexdigest() != spec.expected_sha256:
        _fail("metadata_sha256_mismatch", "publisher metadata differs from its lock", 409)
    if spec.role == "dumpstatus_json":
        return _validate_dumpstatus_payload(spec, raw)
    if spec.role == "publisher_sha1_manifest":
        return _validate_sha1_manifest_payload(spec, raw)
    _fail("metadata_role_invalid", "metadata validator received an XML member", 500)


def _validate_xml_descriptor(
    spec: WiktionaryMemberSpec,
    descriptor: int,
    progress: Optional[Callable[[bool], None]] = None,
) -> Dict[str, Any]:
    before = os.fstat(descriptor)
    os.lseek(descriptor, 0, os.SEEK_SET)
    parser = xml.parsers.expat.ParserCreate()
    root: List[str] = []
    parser.StartElementHandler = lambda name, _attrs: root.append(name) if not root else None
    decompressor = bz2.BZ2Decompressor()
    expanded = 0
    streams = 1
    pending = b""
    if progress is not None:
        progress(False)
    try:
        while True:
            if decompressor.eof:
                pending = decompressor.unused_data + pending
                if not pending:
                    pending = os.read(descriptor, DEFAULT_CHUNK_BYTES)
                if not pending:
                    break
                _fail("xml_trailing_data", "XML bzip2 object has trailing data", 409)
            if decompressor.needs_input:
                if not pending:
                    pending = os.read(descriptor, DEFAULT_CHUNK_BYTES)
                if not pending:
                    _fail("xml_bzip2_truncated", "XML bzip2 stream is incomplete", 409)
                feed = pending
                pending = b""
            else:
                feed = b""
            output = decompressor.decompress(feed, max_length=DEFAULT_CHUNK_BYTES)
            if output:
                expanded += len(output)
                if expanded > MAX_XML_EXPANDED_BYTES:
                    _fail("xml_expansion_oversize", "XML expansion exceeds its bound", 409)
                parser.Parse(output, False)
                if progress is not None:
                    progress(False)
        parser.Parse(b"", True)
    except (OSError, EOFError, ValueError, xml.parsers.expat.ExpatError) as exc:
        if isinstance(exc, WiktionaryAcquisitionError):
            raise
        raise WiktionaryAcquisitionError(
            "xml_stream_invalid", "XML bzip2 stream does not verify", 409
        ) from exc
    if root[:1] != ["mediawiki"]:
        _fail("xml_root_invalid", "XML root is not MediaWiki", 409)
    after = os.fstat(descriptor)
    if _stable_file_facts(before) != _stable_file_facts(after):
        _fail(
            "managed_file_replaced",
            "managed XML changed while validating",
            503,
        )
    return {"bzip2_streams": streams, "expanded_bytes": expanded, "root": "mediawiki"}


class WiktionaryStreamingVault:
    """Owner-only partial/quarantine/object custody for one closed spec set."""

    def __init__(
        self,
        state_root: Union[str, Path],
        specs: Sequence[WiktionaryMemberSpec],
        *,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        create: bool = False,
    ) -> None:
        if (
            not isinstance(chunk_bytes, int)
            or isinstance(chunk_bytes, bool)
            or not 1 <= chunk_bytes <= MAX_CHUNK_BYTES
        ):
            _fail("chunk_limit_invalid", "I/O chunks must not exceed 8 MiB")
        normalized = list(specs)
        if (
            len(normalized) != EXPECTED_MEMBER_COUNT
            or len({item.member_id for item in normalized}) != len(normalized)
            or tuple(item.language for item in normalized)
            != tuple(language for language in LANGUAGES for _role in ROLES)
            or tuple(item.role for item in normalized) != ROLES * EXPECTED_EDITION_COUNT
        ):
            _fail(
                "member_spec_invalid",
                "member specs must be the ordered unique 18-member custody closure",
            )
        for item in normalized:
            item.validate()
        identities = {
            (
                item.source_lock_id,
                item.source_lock_schema,
                item.source_lock_sha256,
                item.synthetic_fixture,
            )
            for item in normalized
        }
        if len(identities) != 1:
            _fail(
                "member_spec_invalid",
                "member specs cannot mix production and synthetic lock identities",
            )
        (
            self.source_lock_id,
            self.source_lock_schema,
            self.source_lock_sha256,
            self.synthetic_fixture,
        ) = next(iter(identities))
        if self.synthetic_fixture:
            self.member_receipt_schema = FIXTURE_MEMBER_RECEIPT_SCHEMA
            self.partial_receipt_schema = FIXTURE_PARTIAL_RECEIPT_SCHEMA
            self.quarantine_receipt_schema = FIXTURE_QUARANTINE_RECEIPT_SCHEMA
            self.relation_receipt_schema = FIXTURE_RELATION_RECEIPT_SCHEMA
            self.inventory_schema = FIXTURE_INVENTORY_SCHEMA
            self.cohort_receipt_schema = FIXTURE_COHORT_RECEIPT_SCHEMA
        else:
            self.member_receipt_schema = MEMBER_RECEIPT_SCHEMA
            self.partial_receipt_schema = PARTIAL_RECEIPT_SCHEMA
            self.quarantine_receipt_schema = QUARANTINE_RECEIPT_SCHEMA
            self.relation_receipt_schema = RELATION_RECEIPT_SCHEMA
            self.inventory_schema = INVENTORY_SCHEMA
            self.cohort_receipt_schema = COHORT_RECEIPT_SCHEMA
        self.specs = tuple(normalized)
        self.expected_total_bytes = sum(item.expected_bytes for item in normalized)
        self.expected_metadata_bytes = sum(
            item.expected_bytes
            for item in normalized
            if item.role != "pages_articles_xml_bz2"
        )
        self.expected_xml_bytes = sum(
            item.expected_bytes
            for item in normalized
            if item.role == "pages_articles_xml_bz2"
        )
        self.specs_by_language = {
            language: tuple(item for item in normalized if item.language == language)
            for language in LANGUAGES
        }
        self.specs_by_id = {item.member_id: item for item in normalized}
        self.chunk_bytes = chunk_bytes
        self.state_root = _canonical_state_root(state_root, create=create)
        self.root = self.state_root / (
            "wiktionary-acquisition-fixtures"
            if self.synthetic_fixture
            else "wiktionary-acquisition"
        )
        self.partials = self.root / "partials"
        self.objects = self.root / "objects" / "sha256"
        self.receipts = self.root / "receipts" / "members"
        self.relations = self.root / "receipts" / "relations"
        self.inventories = self.root / "inventories"
        self.quarantine = self.root / "quarantine"
        self.locks = self.root / "locks"
        self.cohorts = self.root / "cohorts"
        self.capacity_receipts = self.root / "capacity-receipts"
        if create:
            self.ensure_roots()

    def ensure_roots(self) -> None:
        _ensure_tree(
            self.root,
            (
                "partials",
                "objects",
                "objects/sha256",
                "receipts",
                "receipts/members",
                "receipts/relations",
                "inventories",
                "quarantine",
                "locks",
                "cohorts",
                "capacity-receipts",
            ),
        )

    @staticmethod
    def spec_id(spec: WiktionaryMemberSpec) -> str:
        return _digest_json(spec.as_dict())

    def partial_path(self, spec: WiktionaryMemberSpec) -> Path:
        return self.partials / (self.spec_id(spec) + ".partial")

    def partial_receipt_path(self, spec: WiktionaryMemberSpec) -> Path:
        return self.partials / (self.spec_id(spec) + ".partial.json")

    def member_receipt_path(self, spec: WiktionaryMemberSpec) -> Path:
        return self.receipts / (self.spec_id(spec) + ".json")

    def relation_receipt_path(self, language: str) -> Path:
        if language not in LANGUAGES:
            _fail("language_invalid", "language is outside the locked core six")
        return self.relations / (language + "-" + self.source_lock_sha256 + ".json")

    def inventory_path(self) -> Path:
        return self.inventories / ("inventory-" + self.source_lock_sha256 + ".json")

    def object_path(self, digest: str) -> Path:
        if SHA256_RE.fullmatch(digest) is None:
            _fail("digest_invalid", "object digest is invalid", 503)
        return self.objects / digest[:2] / digest

    def cohort_receipt_path(self) -> Path:
        return self.cohorts / ("cohort-" + self.source_lock_sha256 + ".json")

    def cohort_lock_path(self) -> Path:
        return self.locks / ("cohort-" + self.source_lock_sha256 + ".lock")

    def _receipt_identity(self) -> Dict[str, Any]:
        return {
            "source_lock_id": self.source_lock_id,
            "source_lock_schema": self.source_lock_schema,
            "source_lock_sha256": self.source_lock_sha256,
            "synthetic": self.synthetic_fixture,
        }

    @contextmanager
    def _spec_lock(self, spec: WiktionaryMemberSpec) -> Iterator[None]:
        self.ensure_roots()
        descriptor = _open_regular(
            self.locks / (self.spec_id(spec) + ".lock"), os.O_RDWR | os.O_CREAT
        )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @contextmanager
    def _cohort_lock(self, *, exclusive: bool) -> Iterator[None]:
        """Coordinate member work with the atomic eight-path cohort seal."""

        self.ensure_roots()
        descriptor = _open_regular(
            self.cohort_lock_path(), os.O_RDWR | os.O_CREAT
        )
        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH,
            )
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @staticmethod
    def _directory_entries(path: Path) -> Dict[str, os.stat_result]:
        descriptor = _open_private_directory(path)
        before = os.fstat(descriptor)
        try:
            names = os.listdir(descriptor)
            if len(names) != len(set(names)):
                _fail("managed_closure_invalid", "directory enumeration repeated a name", 503)
            entries = {
                name: os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                for name in names
            }
            if any(stat.S_ISLNK(details.st_mode) for details in entries.values()):
                _fail(
                    "managed_closure_symlink",
                    "managed closure contains a symbolic link",
                    503,
                )
            _revalidate_directory(path, descriptor, before)
            return entries
        finally:
            os.close(descriptor)

    @classmethod
    def _exact_files(cls, path: Path, expected: Sequence[str]) -> None:
        entries = cls._directory_entries(path)
        if set(entries) != set(expected):
            _fail(
                "managed_closure_extra_or_missing",
                "managed closure has a missing or unknown file",
                503,
            )
        for name, details in entries.items():
            if not stat.S_ISREG(details.st_mode):
                _fail(
                    "managed_closure_invalid",
                    "managed closure expected a regular file",
                    503,
                )
            descriptor = _open_regular(path / name, os.O_RDONLY)
            os.close(descriptor)

    def _validate_capacity_namespace(self) -> None:
        entries = self._directory_entries(self.capacity_receipts)
        if self.synthetic_fixture and entries:
            _fail(
                "managed_closure_extra_or_missing",
                "synthetic fixture vault cannot contain production capacity receipts",
                503,
            )
        for name, details in entries.items():
            match = re.fullmatch(r"capacity-([0-9a-f]{64})\.json", name)
            if match is None or not stat.S_ISREG(details.st_mode):
                _fail(
                    "managed_closure_extra_or_missing",
                    "capacity namespace contains an unknown entry",
                    503,
                )
            value = _read_json(self.capacity_receipts / name)
            if (
                set(value)
                != {
                    "schema",
                    "phase",
                    "source_lock_id",
                    "source_lock_schema",
                    "source_lock_sha256",
                    "synthetic",
                    "append_only_observation",
                    "path_disclosed",
                    "filesystem_device",
                    "volume_total_bytes",
                    "immediately_free_bytes",
                    "important_usage_available_bytes",
                    "estimated_reclaimable_bytes",
                    "important_usage_measurement",
                    "build_peak_bytes",
                    "untouched_reserve_bytes",
                    "required_free_bytes",
                    "available_for_start_bytes",
                    "capacity_basis",
                    "measured_at",
                    "expires_at",
                    "receipt_ttl_seconds",
                    "checks",
                    "ok",
                    "result",
                    "claim_limit",
                    "receipt_sha256",
                }
                or value.get("schema") != CAPACITY_SCHEMA
                or value.get("source_lock_id") != SOURCE_LOCK_ID
                or value.get("source_lock_schema") != SOURCE_LOCK_SCHEMA
                or value.get("source_lock_sha256") != LOCK_SHA256
                or value.get("synthetic") is not False
                or value.get("receipt_sha256") != match.group(1)
                or value.get("receipt_sha256") != _receipt_digest(value)
            ):
                _fail(
                    "managed_closure_invalid",
                    "capacity namespace receipt does not verify",
                    503,
                )

    def _managed_closure(
        self, member_receipts: Sequence[Mapping[str, Any]]
    ) -> Dict[str, Any]:
        root_entries = self._directory_entries(self.root)
        if set(root_entries) != set(_MANAGED_DIRECTORIES):
            _fail(
                "managed_closure_extra_or_missing",
                "vault root contains a missing or unknown namespace",
                503,
            )
        if any(not stat.S_ISDIR(details.st_mode) for details in root_entries.values()):
            _fail(
                "managed_closure_invalid",
                "vault root namespaces must be real directories",
                503,
            )

        receipts_entries = self._directory_entries(self.root / "receipts")
        if set(receipts_entries) != {"members", "relations"} or any(
            not stat.S_ISDIR(details.st_mode) for details in receipts_entries.values()
        ):
            _fail(
                "managed_closure_extra_or_missing",
                "receipt namespace is not the exact members/relations closure",
                503,
            )

        member_names = [self.member_receipt_path(spec).name for spec in self.specs]
        relation_names = [self.relation_receipt_path(language).name for language in LANGUAGES]
        self._exact_files(self.receipts, member_names)
        self._exact_files(self.relations, relation_names)
        self._exact_files(self.partials, ())
        self._exact_files(self.quarantine, ())

        expected_lock_names = {
            self.spec_id(spec) + ".lock" for spec in self.specs
        } | {self.cohort_lock_path().name}
        self._exact_files(self.locks, tuple(sorted(expected_lock_names)))

        inventory_names = set(self._directory_entries(self.inventories))
        if inventory_names not in (set(), {self.inventory_path().name}):
            _fail(
                "managed_closure_extra_or_missing",
                "inventory namespace contains an unknown entry",
                503,
            )
        if inventory_names:
            self._exact_files(self.inventories, (self.inventory_path().name,))
        cohort_names = set(self._directory_entries(self.cohorts))
        if cohort_names not in (set(), {self.cohort_receipt_path().name}):
            _fail(
                "managed_closure_extra_or_missing",
                "cohort namespace contains an unknown entry",
                503,
            )
        if cohort_names:
            self._exact_files(self.cohorts, (self.cohort_receipt_path().name,))

        object_root_entries = self._directory_entries(self.root / "objects")
        if set(object_root_entries) != {"sha256"} or not stat.S_ISDIR(
            object_root_entries["sha256"].st_mode
        ):
            _fail(
                "managed_closure_extra_or_missing",
                "object namespace is not the exact SHA-256 closure",
                503,
            )
        expected_objects = {str(row["local_sha256"]) for row in member_receipts}
        expected_prefixes = {digest[:2] for digest in expected_objects}
        prefix_entries = self._directory_entries(self.objects)
        if set(prefix_entries) != expected_prefixes or any(
            not stat.S_ISDIR(details.st_mode) for details in prefix_entries.values()
        ):
            _fail(
                "managed_closure_extra_or_missing",
                "object CAS contains a missing or unknown prefix",
                503,
            )
        for prefix in sorted(expected_prefixes):
            self._exact_files(
                self.objects / prefix,
                tuple(sorted(digest for digest in expected_objects if digest[:2] == prefix)),
            )
        self._validate_capacity_namespace()
        return {
            "policy": "closed_managed_vault_v1",
            "artifact_identity_count": EXPECTED_MEMBER_COUNT,
            "object_reference_count": EXPECTED_MEMBER_COUNT,
            "unique_cas_object_count": len(expected_objects),
            "cas_deduplication_by_digest": True,
            "unknown_entry_count": 0,
            "symlink_count": 0,
            "partial_entry_count": 0,
            "quarantine_entry_count": 0,
            "self_receipt_namespaces": "zero_before_atomic_publish_exact_one_after",
        }

    @staticmethod
    def _header(response: Any, name: str) -> Optional[str]:
        headers = getattr(response, "headers", {})
        value = headers.get(name) if hasattr(headers, "get") else None
        return None if value is None else str(value)

    @staticmethod
    def _read_response(response: Any, size: int) -> bytes:
        try:
            value = response.read(size)
        except Exception as exc:
            raise WiktionaryAcquisitionError(
                "fetch_interrupted", "transport read ended before verification", 503
            ) from exc
        if not isinstance(value, (bytes, bytearray, memoryview)):
            _fail("stream_invalid", "transport did not return bytes", 409)
        return bytes(value)

    def _object_facts(
        self,
        digest: str,
        expected_bytes: int,
        *,
        deep: bool,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Tuple[str, str]:
        path = self.object_path(digest)
        descriptor = _open_regular(path, os.O_RDONLY)
        try:
            details = os.fstat(descriptor)
            if details.st_size != expected_bytes:
                _fail("object_integrity_failed", "object length differs from its receipt", 503)
            if deep:
                total, sha1, sha256 = _hash_descriptor(
                    descriptor, self.chunk_bytes, progress
                )
                if total != expected_bytes or sha256 != digest:
                    _fail("object_integrity_failed", "object content address does not verify", 503)
                _revalidate_regular(path, descriptor, details)
                return sha1, sha256
            _revalidate_regular(path, descriptor, details)
        finally:
            os.close(descriptor)
        return "not_recomputed", digest

    def verified_member(
        self,
        spec: WiktionaryMemberSpec,
        *,
        deep: bool = True,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        spec.validate()
        path = self.member_receipt_path(spec)
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        expected_fields = {
            "schema",
            "source_lock_id",
            "source_lock_schema",
            "source_lock_sha256",
            "synthetic",
            "member",
            "role",
            "expected_bytes",
            "observed_bytes",
            "expected_sha256",
            "publisher_sha1",
            "observed_sha1",
            "local_sha256",
            "object_relpath",
            "transport_validators",
            "semantic_validation",
            "verified",
            "queryable",
            "extraction_eligible",
            "backup_verified",
            "promotion_allowed",
            "rights",
            "truth_boundary",
            "receipt_sha256",
        }
        digest = value.get("local_sha256")
        if (
            set(value) != expected_fields
            or value.get("schema") != self.member_receipt_schema
            or value.get("source_lock_id") != self.source_lock_id
            or value.get("source_lock_schema") != self.source_lock_schema
            or value.get("source_lock_sha256") != self.source_lock_sha256
            or value.get("synthetic") is not self.synthetic_fixture
            or value.get("member") != spec.as_dict()
            or value.get("role") != spec.role
            or value.get("expected_bytes") != spec.expected_bytes
            or value.get("observed_bytes") != spec.expected_bytes
            or value.get("expected_sha256") != spec.expected_sha256
            or value.get("publisher_sha1") != spec.publisher_sha1
            or not isinstance(value.get("observed_sha1"), str)
            or SHA1_RE.fullmatch(value["observed_sha1"]) is None
            or not isinstance(digest, str)
            or SHA256_RE.fullmatch(digest) is None
            or spec.expected_sha256 is not None
            and digest != spec.expected_sha256
            or spec.role == "pages_articles_xml_bz2"
            and value.get("observed_sha1") != spec.publisher_sha1
            or value.get("object_relpath") != "objects/sha256/%s/%s" % (digest[:2], digest)
            or not _transport_validators_valid(spec, value.get("transport_validators"))
            or value.get("semantic_validation") != _semantic_validation_claim(spec)
            or value.get("verified") is not True
            or value.get("queryable") is not False
            or value.get("extraction_eligible") is not False
            or value.get("backup_verified") is not False
            or value.get("promotion_allowed") is not False
            or value.get("rights") != _rights_boundary()
            or value.get("truth_boundary") != _truth_boundary()
            or value.get("receipt_sha256") != _receipt_digest(value)
        ):
            _fail("member_receipt_invalid", "member receipt does not verify", 503)
        observed_sha1, _observed_sha256 = self._object_facts(
            digest, spec.expected_bytes, deep=deep, progress=progress
        )
        if deep:
            if observed_sha1 != value["observed_sha1"]:
                _fail("member_receipt_invalid", "object SHA-1 differs from its receipt", 503)
            if spec.role == "pages_articles_xml_bz2" and observed_sha1 != spec.publisher_sha1:
                _fail("member_receipt_invalid", "XML differs from publisher SHA-1", 503)
            if spec.expected_sha256 is not None and digest != spec.expected_sha256:
                _fail("member_receipt_invalid", "publisher metadata differs from its lock", 503)
        return value

    def _quarantine_partial(
        self,
        spec: WiktionaryMemberSpec,
        reason: str,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> None:
        partial = self.partial_path(spec)
        partial_receipt = self.partial_receipt_path(spec)
        if not partial.exists() and not partial.is_symlink():
            return
        target = self.quarantine / (
            self.spec_id(spec) + "-" + uuid.uuid4().hex + ".partial"
        )
        prior_path = Path(str(target) + ".prior.json")
        record_path = Path(str(target) + ".json")
        basis = {
            "schema": self.quarantine_receipt_schema,
            **self._receipt_identity(),
            "member_id": spec.member_id,
            "reason": reason,
            "truth_state": "quarantined",
            "queryable": False,
            "promotion_allowed": False,
        }
        record = {**basis, "receipt_sha256": _digest_json(basis)}
        moved_partial = False
        moved_prior = False
        partial_identity = _path_identity(partial, kind="file")
        prior_identity: Optional[Tuple[int, int]] = None
        record_identity: Optional[Tuple[int, int]] = None
        try:
            if progress is not None:
                progress(True)
            _guarded_replace(partial, target)
            moved_partial = True
            _require_path_identity(
                target,
                partial_identity,
                kind="file",
                code="quarantine_target_identity_drift",
            )
            if progress is not None:
                progress(True)
            if partial_receipt.exists() and not partial_receipt.is_symlink():
                prior_identity = _path_identity(partial_receipt, kind="file")
                _guarded_replace(partial_receipt, prior_path)
                moved_prior = True
                _require_path_identity(
                    prior_path,
                    prior_identity,
                    kind="file",
                    code="quarantine_prior_identity_drift",
                )
                if progress is not None:
                    progress(True)
            record_identity = _write_json_exclusive(record_path, record)
            if progress is not None:
                progress(True)
        except BaseException as original:
            cleanup_errors: List[BaseException] = []
            if record_identity is not None and (
                record_path.exists() or record_path.is_symlink()
            ):
                try:
                    _require_path_identity(
                        record_path,
                        record_identity,
                        kind="file",
                        code="quarantine_record_rollback_identity_drift",
                    )
                    _guarded_unlink(record_path)
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if moved_prior and (prior_path.exists() or prior_path.is_symlink()):
                try:
                    assert prior_identity is not None
                    if partial_receipt.exists() or partial_receipt.is_symlink():
                        raise WiktionaryAcquisitionError(
                            "quarantine_rollback_conflict",
                            "partial receipt rollback path is occupied",
                            503,
                        )
                    _require_path_identity(
                        prior_path,
                        prior_identity,
                        kind="file",
                        code="quarantine_prior_rollback_identity_drift",
                    )
                    _guarded_replace(prior_path, partial_receipt)
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if moved_partial and (target.exists() or target.is_symlink()):
                try:
                    if partial.exists() or partial.is_symlink():
                        raise WiktionaryAcquisitionError(
                            "quarantine_rollback_conflict",
                            "partial rollback path is occupied",
                            503,
                        )
                    _require_path_identity(
                        target,
                        partial_identity,
                        kind="file",
                        code="quarantine_target_rollback_identity_drift",
                    )
                    _guarded_replace(target, partial)
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if cleanup_errors:
                _raise_cleanup_failure(
                    "quarantine_rollback_failed",
                    "Wiktionary quarantine publication could not be rolled back",
                    original,
                    cleanup_errors[0],
                )
            raise

    def acquire(
        self,
        spec: WiktionaryMemberSpec,
        transport: Any,
        *,
        byte_budget: int,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        spec.validate()
        if (
            not isinstance(byte_budget, int)
            or isinstance(byte_budget, bool)
            or not 1 <= byte_budget <= 512 * 1024 * 1024
        ):
            _fail("byte_budget_invalid", "worker byte budget is outside its bound")
        with self._cohort_lock(exclusive=False):
            with self._spec_lock(spec):
                existing = self.verified_member(spec, deep=True, progress=progress)
                if existing is not None:
                    return existing
                return self._acquire_locked(
                    spec,
                    transport,
                    byte_budget,
                    progress,
                    capacity_close,
                )

    def _acquire_locked(
        self,
        spec: WiktionaryMemberSpec,
        transport: Any,
        byte_budget: int,
        progress: Optional[Callable[[bool], None]],
        capacity_close: Optional[Callable[[], Mapping[str, Any]]],
    ) -> Dict[str, Any]:
        partial = self.partial_path(spec)
        descriptor = _open_regular(partial, os.O_RDWR | os.O_CREAT)
        started = time.monotonic()
        validators: Optional[Dict[str, str]] = None
        observed = 0
        observed_sha1 = hashlib.sha1(b"").hexdigest()
        observed_sha256 = hashlib.sha256(b"").hexdigest()
        try:
            observed, observed_sha1, observed_sha256 = _hash_descriptor(
                descriptor, self.chunk_bytes, progress
            )
            if observed > spec.expected_bytes:
                _fail("partial_oversize", "partial exceeds the exact member length", 409)
            if spec.role != "pages_articles_xml_bz2" and observed:
                _fail(
                    "metadata_resume_forbidden",
                    "publisher metadata is acquired by one exact non-resumable GET",
                    409,
                )
            if spec.role != "pages_articles_xml_bz2" and byte_budget < spec.expected_bytes:
                _fail(
                    "metadata_budget_too_small",
                    "publisher metadata byte budget cannot cover its exact response",
                    409,
                )
            partial_receipt_path = self.partial_receipt_path(spec)
            if observed:
                if not partial_receipt_path.exists() and not partial_receipt_path.is_symlink():
                    _fail("partial_receipt_missing", "resumable XML lacks its validator receipt", 409)
                prior = _read_json(partial_receipt_path)
                expected_fields = {
                    "schema",
                    "source_lock_id",
                    "source_lock_schema",
                    "source_lock_sha256",
                    "synthetic",
                    "member_id",
                    "role",
                    "expected_bytes",
                    "observed_bytes",
                    "observed_sha1",
                    "observed_sha256",
                    "transport_validators",
                    "verified",
                    "queryable",
                    "truth_state",
                    "receipt_sha256",
                }
                if (
                    set(prior) != expected_fields
                    or prior.get("schema") != self.partial_receipt_schema
                    or prior.get("source_lock_id") != self.source_lock_id
                    or prior.get("source_lock_schema") != self.source_lock_schema
                    or prior.get("source_lock_sha256") != self.source_lock_sha256
                    or prior.get("synthetic") is not self.synthetic_fixture
                    or prior.get("member_id") != spec.member_id
                    or prior.get("role") != spec.role
                    or prior.get("expected_bytes") != spec.expected_bytes
                    or prior.get("observed_bytes") != observed
                    or prior.get("observed_sha1") != observed_sha1
                    or prior.get("observed_sha256") != observed_sha256
                    or not _transport_validators_valid(spec, prior.get("transport_validators"))
                    or prior.get("verified") is not False
                    or prior.get("queryable") is not False
                    or prior.get("truth_state") != "partial"
                    or prior.get("receipt_sha256") != _receipt_digest(prior)
                ):
                    _fail("partial_receipt_invalid", "resumable XML receipt drifted", 409)
                validators = dict(prior["transport_validators"])
            sha1 = hashlib.sha1()
            sha256 = hashlib.sha256()
            os.lseek(descriptor, 0, os.SEEK_SET)
            while True:
                if progress is not None:
                    progress(False)
                chunk = os.read(descriptor, self.chunk_bytes)
                if not chunk:
                    break
                sha1.update(chunk)
                sha256.update(chunk)
                if progress is not None:
                    progress(False)
            if sha1.hexdigest() != observed_sha1 or sha256.hexdigest() != observed_sha256:
                _fail("partial_integrity_failed", "partial hash replay changed", 503)
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining_budget = byte_budget
            if observed < spec.expected_bytes:
                try:
                    response = transport.open(spec.source_url, observed, validators)
                except TypeError:
                    if not spec.synthetic_fixture:
                        raise
                    response = transport.open(spec.source_url, observed)
                try:
                    if getattr(response, "url", None) != spec.source_url:
                        _fail("redirect_or_url_drift", "final transport URL differs from the lock", 409)
                    status = getattr(response, "status", None)
                    if observed == 0 and status != 200:
                        _fail("http_status_invalid", "fresh acquisition requires status 200", 409)
                    response_validators = {
                        "etag": self._header(response, "ETag"),
                        "last_modified": self._header(response, "Last-Modified"),
                    }
                    if spec.role == "pages_articles_xml_bz2":
                        if not _transport_validators_valid(spec, response_validators):
                            _fail(
                                "resume_validator_invalid",
                                "XML response lacks safe ETag and Last-Modified validators",
                                409,
                            )
                        if validators is not None and response_validators != validators:
                            _fail(
                                "resume_validator_drift",
                                "XML response validators changed during resume",
                                409,
                            )
                        validators = {key: str(value) for key, value in response_validators.items()}
                    if observed > 0:
                        expected_range = "bytes %d-%d/%d" % (
                            observed,
                            spec.expected_bytes - 1,
                            spec.expected_bytes,
                        )
                        if status != 206 or self._header(response, "Content-Range") != expected_range:
                            _fail("resume_range_invalid", "resume range differs from exact remaining bytes", 409)
                    content_encoding = self._header(response, "Content-Encoding")
                    if content_encoding is not None and content_encoding.casefold() not in {"", "identity"}:
                        _fail("content_encoding_invalid", "content encoding would change locked bytes", 409)
                    content_length = self._header(response, "Content-Length")
                    try:
                        length = int(str(content_length))
                    except (TypeError, ValueError) as exc:
                        raise WiktionaryAcquisitionError(
                            "content_length_invalid", "Content-Length is required and numeric", 409
                        ) from exc
                    if length != spec.expected_bytes - observed:
                        _fail("content_length_invalid", "Content-Length differs from exact remaining bytes", 409)
                    while observed < spec.expected_bytes and remaining_budget > 0:
                        if progress is not None:
                            progress(False)
                        request = min(
                            self.chunk_bytes,
                            spec.expected_bytes - observed,
                            remaining_budget,
                        )
                        chunk = self._read_response(response, request)
                        # The capacity heartbeat can fail while the network
                        # read blocks.  Re-check after read and before these
                        # bytes are written into managed custody.
                        if progress is not None:
                            progress(True)
                        if not chunk:
                            _fail("stream_truncated", "transport ended before exact bytes", 503)
                        if len(chunk) > request:
                            _fail("stream_overread", "transport exceeded bounded read request", 409)
                        _write_all(descriptor, chunk)
                        sha1.update(chunk)
                        sha256.update(chunk)
                        observed += len(chunk)
                        remaining_budget -= len(chunk)
                        if progress is not None:
                            progress(False)
                        if time.monotonic() - started > 3600:
                            _fail("fetch_deadline_exceeded", "bounded acquisition step exceeded one hour", 503)
                    if observed == spec.expected_bytes:
                        extra = self._read_response(response, 1)
                        if extra:
                            _fail("stream_oversize", "transport supplied bytes beyond the lock", 409)
                        if progress is not None:
                            progress(True)
                finally:
                    if hasattr(response, "close"):
                        response.close()
            if progress is not None:
                progress(True)
            os.fsync(descriptor)
            observed_sha1 = sha1.hexdigest()
            observed_sha256 = sha256.hexdigest()
            if observed == spec.expected_bytes:
                if spec.role == "pages_articles_xml_bz2":
                    if observed_sha1 != spec.publisher_sha1:
                        _fail("publisher_sha1_mismatch", "XML differs from publisher SHA-1", 409)
                    _validate_xml_descriptor(spec, descriptor, progress)
                else:
                    _validate_metadata_descriptor(spec, descriptor)
        except Exception as exc:
            if "sha1" in locals() and "sha256" in locals():
                observed_sha1 = sha1.hexdigest()
                observed_sha256 = sha256.hexdigest()
            try:
                os.fsync(descriptor)
            except OSError:
                pass
            reason = exc.code if isinstance(exc, WiktionaryAcquisitionError) else "acquisition_failed"
            resumable = spec.role == "pages_articles_xml_bz2" and (
                reason.startswith("capacity_")
                or reason
                in {
                    "fetch_failed",
                    "fetch_interrupted",
                    "fetch_deadline_exceeded",
                    "stream_truncated",
                    "acquisition_interrupted",
                }
            )
            os.close(descriptor)
            descriptor = -1
            if resumable and observed and validators is not None:
                basis = {
                    "schema": self.partial_receipt_schema,
                    **self._receipt_identity(),
                    "member_id": spec.member_id,
                    "role": spec.role,
                    "expected_bytes": spec.expected_bytes,
                    "observed_bytes": observed,
                    "observed_sha1": observed_sha1,
                    "observed_sha256": observed_sha256,
                    "transport_validators": validators,
                    "verified": False,
                    "queryable": False,
                    "truth_state": "partial",
                }
                _write_json_replace(
                    self.partial_receipt_path(spec),
                    {**basis, "receipt_sha256": _digest_json(basis)},
                )
            if not resumable:
                self._quarantine_partial(spec, reason, progress=progress)
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if observed < spec.expected_bytes:
            basis = {
                "schema": self.partial_receipt_schema,
                **self._receipt_identity(),
                "member_id": spec.member_id,
                "role": spec.role,
                "expected_bytes": spec.expected_bytes,
                "observed_bytes": observed,
                "observed_sha1": observed_sha1,
                "observed_sha256": observed_sha256,
                "transport_validators": validators,
                "verified": False,
                "queryable": False,
                "truth_state": "partial",
            }
            partial_receipt = {**basis, "receipt_sha256": _digest_json(basis)}
            _write_json_replace(self.partial_receipt_path(spec), partial_receipt)
            return partial_receipt
        if progress is not None:
            progress(True)
        object_dir = self.objects / observed_sha256[:2]
        _private_directory(object_dir, create=True)
        target = object_dir / observed_sha256
        object_published = False
        receipt_published = False
        object_identity: Optional[Tuple[int, int]] = None
        receipt_identity: Optional[Tuple[int, int]] = None
        if target.exists() or target.is_symlink():
            self._object_facts(
                observed_sha256,
                spec.expected_bytes,
                deep=True,
                progress=progress,
            )
        else:
            if progress is not None:
                progress(True)
            object_identity = _path_identity(partial, kind="file")
            _guarded_replace(partial, target)
            object_published = True
            _require_path_identity(
                target,
                object_identity,
                kind="file",
                code="object_publication_identity_drift",
            )
            if progress is not None:
                progress(True)
        published_sha1, _published_sha256 = self._object_facts(
            observed_sha256,
            spec.expected_bytes,
            deep=True,
            progress=progress,
        )
        if published_sha1 != observed_sha1:
            _fail(
                "object_publication_failed",
                "published object differs from the verified staging bytes",
                503,
            )
        basis = {
            "schema": self.member_receipt_schema,
            **self._receipt_identity(),
            "member": spec.as_dict(),
            "role": spec.role,
            "expected_bytes": spec.expected_bytes,
            "observed_bytes": observed,
            "expected_sha256": spec.expected_sha256,
            "publisher_sha1": spec.publisher_sha1,
            "observed_sha1": observed_sha1,
            "local_sha256": observed_sha256,
            "object_relpath": "objects/sha256/%s/%s" % (
                observed_sha256[:2],
                observed_sha256,
            ),
            "transport_validators": validators,
            "semantic_validation": _semantic_validation_claim(spec),
            "verified": True,
            "queryable": False,
            "extraction_eligible": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "rights": _rights_boundary(),
            "truth_boundary": _truth_boundary(),
        }
        receipt = {**basis, "receipt_sha256": _digest_json(basis)}
        path = self.member_receipt_path(spec)
        try:
            if progress is not None:
                progress(True)
            try:
                receipt_identity = _write_json_exclusive(path, receipt)
                receipt_published = True
            except FileExistsError:
                if self.verified_member(spec, deep=True) != receipt:
                    _fail(
                        "member_receipt_conflict",
                        "immutable member receipt conflicts",
                        409,
                    )
            if progress is not None:
                progress(True)
            if capacity_close is not None:
                capacity_close()
        except BaseException as original:
            cleanup_errors: List[BaseException] = []
            if receipt_published:
                try:
                    assert receipt_identity is not None
                    _require_path_identity(
                        path,
                        receipt_identity,
                        kind="file",
                        code="receipt_rollback_identity_drift",
                    )
                    _guarded_unlink(path)
                    if path.exists() or path.is_symlink():
                        raise WiktionaryAcquisitionError(
                            "receipt_rollback_incomplete",
                            "Wiktionary member receipt remains after rollback",
                            503,
                        )
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if object_published:
                try:
                    assert object_identity is not None
                    if not target.exists() and not target.is_symlink():
                        raise WiktionaryAcquisitionError(
                            "publication_rollback_missing",
                            "published Wiktionary object is unavailable",
                            503,
                        )
                    if partial.exists() or partial.is_symlink():
                        raise WiktionaryAcquisitionError(
                            "publication_rollback_conflict",
                            "Wiktionary partial rollback path is occupied",
                            503,
                        )
                    _require_path_identity(
                        target,
                        object_identity,
                        kind="file",
                        code="object_rollback_identity_drift",
                    )
                    _guarded_replace(target, partial)
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            # Restore retryable staging truth after a failed logical commit.
            # XML may resume only with its exact validator/hash receipt;
            # publisher metadata is deliberately non-resumable and returns to
            # the pre-attempt absent staging state.
            try:
                if spec.role == "pages_articles_xml_bz2" and (
                    partial.exists() or partial.is_symlink()
                ):
                    partial_basis = {
                        "schema": self.partial_receipt_schema,
                        **self._receipt_identity(),
                        "member_id": spec.member_id,
                        "role": spec.role,
                        "expected_bytes": spec.expected_bytes,
                        "observed_bytes": observed,
                        "observed_sha1": observed_sha1,
                        "observed_sha256": observed_sha256,
                        "transport_validators": validators,
                        "verified": False,
                        "queryable": False,
                        "truth_state": "partial",
                    }
                    _write_json_replace(
                        self.partial_receipt_path(spec),
                        {
                            **partial_basis,
                            "receipt_sha256": _digest_json(partial_basis),
                        },
                    )
                elif spec.role != "pages_articles_xml_bz2":
                    _guarded_unlink(partial, missing_ok=True)
                    _guarded_unlink(self.partial_receipt_path(spec), missing_ok=True)
            except BaseException as cleanup:
                cleanup_errors.append(cleanup)
            if cleanup_errors:
                _raise_cleanup_failure(
                    "publication_rollback_failed",
                    "Wiktionary object/receipt rollback failed",
                    original,
                    cleanup_errors[0],
                )
            raise
        _guarded_unlink(partial, missing_ok=True)
        _guarded_unlink(self.partial_receipt_path(spec), missing_ok=True)
        return receipt

    def _member_row(
        self, spec: WiktionaryMemberSpec, receipt: Mapping[str, Any]
    ) -> Dict[str, Any]:
        return {
            "member_id": spec.member_id,
            "relation_id": spec.relation_id,
            "language": spec.language,
            "role": spec.role,
            "expected_bytes": spec.expected_bytes,
            "expected_sha256": spec.expected_sha256,
            "publisher_sha1": spec.publisher_sha1,
            "local_sha256": receipt["local_sha256"],
            "member_receipt_sha256": receipt["receipt_sha256"],
        }

    def _relation_basis(
        self,
        language: str,
        *,
        deep: bool,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Dict[str, Any]:
        specs = self.specs_by_language[language]
        by_role = {item.role: item for item in specs}
        receipts: Dict[str, Dict[str, Any]] = {}
        rows = []
        for spec in specs:
            receipt = self.verified_member(
                spec, deep=deep, progress=progress
            )
            if receipt is None:
                _fail(
                    "relation_incomplete",
                    "all three exact edition artifacts must verify",
                    409,
                )
            receipts[spec.role] = receipt
            rows.append(self._member_row(spec, receipt))
        dumpstatus = by_role["dumpstatus_json"]
        sha1sums = by_role["publisher_sha1_manifest"]
        xml = by_role["pages_articles_xml_bz2"]
        dump_path = self.object_path(receipts[dumpstatus.role]["local_sha256"])
        dump_descriptor = _open_regular(dump_path, os.O_RDONLY)
        try:
            dump_details = os.fstat(dump_descriptor)
            dump_proof = _validate_metadata_descriptor(dumpstatus, dump_descriptor)
            _revalidate_regular(dump_path, dump_descriptor, dump_details)
        finally:
            os.close(dump_descriptor)
        sha_path = self.object_path(receipts[sha1sums.role]["local_sha256"])
        sha_descriptor = _open_regular(sha_path, os.O_RDONLY)
        try:
            sha_details = os.fstat(sha_descriptor)
            sha_proof = _validate_metadata_descriptor(sha1sums, sha_descriptor)
            _revalidate_regular(sha_path, sha_descriptor, sha_details)
        finally:
            os.close(sha_descriptor)
        if deep:
            xml_path = self.object_path(receipts[xml.role]["local_sha256"])
            xml_descriptor = _open_regular(xml_path, os.O_RDONLY)
            try:
                xml_details = os.fstat(xml_descriptor)
                total, observed_sha1, observed_sha256 = _hash_descriptor(
                    xml_descriptor, self.chunk_bytes
                )
                if (
                    total != xml.expected_bytes
                    or observed_sha1 != xml.publisher_sha1
                    or observed_sha256 != receipts[xml.role]["local_sha256"]
                ):
                    _fail(
                        "object_integrity_failed",
                        "XML relation object differs from its exact receipt",
                        503,
                    )
                _validate_xml_descriptor(xml, xml_descriptor)
                _revalidate_regular(xml_path, xml_descriptor, xml_details)
            finally:
                os.close(xml_descriptor)
        expected_relation = {
            "filename": xml.xml_filename,
            "url": xml.xml_source_url,
            "bytes": xml.xml_expected_bytes,
            "publisher_sha1": xml.publisher_sha1,
        }
        if (
            {key: dump_proof[key] for key in expected_relation} != expected_relation
            or sha_proof
            != {
                "filename": xml.xml_filename,
                "publisher_sha1": xml.publisher_sha1,
            }
        ):
            _fail("relation_conflict", "publisher relation proofs conflict", 409)
        return {
            "schema": self.relation_receipt_schema,
            **self._receipt_identity(),
            "relation_id": xml.relation_id,
            "language": language,
            "dumpstatus_job": xml.dumpstatus_job,
            "artifact_count": 3,
            "artifacts": rows,
            "relation_proof": {
                "dumpstatus": dump_proof,
                "sha1_manifest": sha_proof,
                "xml": {
                    "filename": xml.xml_filename,
                    "url": xml.xml_source_url,
                    "bytes": xml.xml_expected_bytes,
                    "publisher_sha1": xml.publisher_sha1,
                    "local_sha256": receipts[xml.role]["local_sha256"],
                },
            },
            "offline_revalidated": True,
            "xml_stream_integrity": {
                "bzip2_streams_valid": True,
                "xml_parse_valid": True,
                "root": "mediawiki",
                "trailing_data_rejected": True,
            },
            "verified": True,
            "queryable": False,
            "extraction_eligible": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "truth_boundary": _truth_boundary(),
        }

    def _seal_relation_unlocked(
        self,
        language: str,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Dict[str, Any]:
        basis = self._relation_basis(
            language, deep=True, progress=progress
        )
        receipt = {**basis, "receipt_sha256": _digest_json(basis)}
        path = self.relation_receipt_path(language)
        try:
            _write_json_exclusive(path, receipt)
        except FileExistsError:
            if self.verified_relation(language, deep=True) != receipt:
                _fail("relation_receipt_conflict", "immutable relation receipt conflicts", 409)
        return receipt

    def seal_relation(self, language: str) -> Dict[str, Any]:
        with self._cohort_lock(exclusive=False):
            return self._seal_relation_unlocked(language)

    def verified_relation(
        self, language: str, *, deep: bool
    ) -> Optional[Dict[str, Any]]:
        path = self.relation_receipt_path(language)
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        basis = self._relation_basis(language, deep=deep)
        if value != {**basis, "receipt_sha256": _digest_json(basis)}:
            _fail("relation_receipt_invalid", "relation receipt does not verify", 503)
        return value

    def _inventory_basis_from_rows(
        self,
        members: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
        member_receipts: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        receipts = list(member_receipts or ())
        if not receipts:
            for spec in self.specs:
                receipt = self.verified_member(spec, deep=False)
                if receipt is None:
                    _fail(
                        "cohort_incomplete",
                        "all 18 exact artifacts must verify",
                        409,
                    )
                receipts.append(receipt)
        return {
            "schema": self.inventory_schema,
            **self._receipt_identity(),
            "snapshot_date": SNAPSHOT_DATE,
            "member_count": 18,
            "relation_count": 6,
            "role_counts": {
                "dumpstatus_json": 6,
                "publisher_sha1_manifest": 6,
                "pages_articles_xml_bz2": 6,
            },
            "metadata_total_bytes": self.expected_metadata_bytes,
            "xml_total_bytes": self.expected_xml_bytes,
            "expected_total_bytes": self.expected_total_bytes,
            "members": [dict(row) for row in members],
            "relations": [dict(row) for row in relations],
            "closed_missing_extra_and_symlink_policy": True,
            "managed_closure": self._managed_closure(receipts),
            "offline_revalidated": True,
            "queryable": False,
            "extraction_eligible": False,
        }

    def _inventory_basis(self, *, deep: bool) -> Dict[str, Any]:
        members = []
        member_receipts = []
        for spec in self.specs:
            # Deep relation verification below covers every member exactly in
            # its three-artifact edition relation.  This first pass binds the
            # inventory rows without redundantly decompressing all XML twice.
            receipt = self.verified_member(spec, deep=False)
            if receipt is None:
                _fail("cohort_incomplete", "all 18 exact artifacts must verify", 409)
            members.append(self._member_row(spec, receipt))
            member_receipts.append(receipt)
        relations = []
        for language in LANGUAGES:
            relation = self.verified_relation(language, deep=deep)
            if relation is None:
                _fail("cohort_incomplete", "all six relation proofs must verify", 409)
            relations.append(
                {
                    "relation_id": relation["relation_id"],
                    "language": language,
                    "receipt_sha256": relation["receipt_sha256"],
                }
            )
        return self._inventory_basis_from_rows(
            members, relations, member_receipts
        )

    def _seal_inventory_unlocked(self) -> Dict[str, Any]:
        # Inventory publication is an integrity assertion, not a receipt-count
        # projection.  The deep basis re-opens all 18 objects through the six
        # edition relations, rehashes their current bytes, and re-runs the
        # publisher-metadata and XML semantic validators before any inventory
        # receipt can become visible.
        basis = self._inventory_basis(deep=True)
        inventory = {**basis, "inventory_sha256": _digest_json(basis)}
        path = self.inventory_path()
        try:
            _write_json_exclusive(path, inventory)
        except FileExistsError:
            if self.verified_inventory(deep=True) != inventory:
                _fail("inventory_conflict", "immutable inventory conflicts", 409)
        return inventory

    def seal_inventory(self) -> Dict[str, Any]:
        with self._cohort_lock(exclusive=False):
            return self._seal_inventory_unlocked()

    def verified_inventory(self, *, deep: bool) -> Optional[Dict[str, Any]]:
        path = self.inventory_path()
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        basis = self._inventory_basis(deep=deep)
        if value != {**basis, "inventory_sha256": _digest_json(basis)}:
            _fail("inventory_invalid", "18-member inventory does not verify", 503)
        return value

    def seal_cohort(
        self,
        *,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Publish the six relations, inventory, and cohort as one rollback unit.

        The capacity reservation is closed only after all eight immutable
        targets re-read exactly.  Any capacity, interruption, verification, or
        close failure removes only files created by this invocation; targets
        that existed before the transaction are never removed.
        """

        self.ensure_roots()
        with self._cohort_lock(exclusive=True):
            created: List[Tuple[Path, Tuple[int, int]]] = []

            def track_new(path: Path, existed_before: bool) -> None:
                if existed_before:
                    return
                created.append((path, _path_identity(path, kind="file")))

            def publish(
                path: Path,
                value: Mapping[str, Any],
                conflict_code: str,
                conflict_message: str,
            ) -> None:
                if path.exists() or path.is_symlink():
                    if _read_json(path) != value:
                        _fail(conflict_code, conflict_message, 409)
                    return
                try:
                    identity = _write_json_exclusive(path, value)
                except FileExistsError:
                    if _read_json(path) != value:
                        _fail(conflict_code, conflict_message, 409)
                else:
                    created.append((path, identity))

            try:
                if progress is not None:
                    progress(True)
                relations = []
                for language in LANGUAGES:
                    relation_path = self.relation_receipt_path(language)
                    relation_existed = (
                        relation_path.exists() or relation_path.is_symlink()
                    )
                    relation = self._seal_relation_unlocked(
                        language, progress=progress
                    )
                    track_new(relation_path, relation_existed)
                    relations.append(relation)

                # Relations must be visible before the source-hardening
                # closure can prove its exact namespaces. The inventory and
                # cohort remain part of this same rollback unit.
                inventory_path = self.inventory_path()
                inventory_existed = (
                    inventory_path.exists() or inventory_path.is_symlink()
                )
                inventory = self._seal_inventory_unlocked()
                track_new(inventory_path, inventory_existed)
                basis = {
                    "schema": self.cohort_receipt_schema,
                    **self._receipt_identity(),
                    "snapshot_date": SNAPSHOT_DATE,
                    "member_count": 18,
                    "relation_count": 6,
                    "expected_total_bytes": self.expected_total_bytes,
                    "observed_total_bytes": self.expected_total_bytes,
                    "inventory_sha256": inventory["inventory_sha256"],
                    "relation_receipt_sha256s": [
                        row["receipt_sha256"] for row in relations
                    ],
                    "atomic_18_of_18_closure": True,
                    "offline_revalidated": True,
                    "verified": True,
                    "queryable": False,
                    "extraction_eligible": False,
                    "backup_verified": False,
                    "promotion_allowed": False,
                    "rights": _rights_boundary(),
                    "truth_boundary": _truth_boundary(),
                }
                receipt = {**basis, "receipt_sha256": _digest_json(basis)}
                publish(
                    self.cohort_receipt_path(),
                    receipt,
                    "cohort_receipt_conflict",
                    "immutable cohort receipt conflicts",
                )

                published = self.verified_cohort(deep=True)
                if published != receipt:
                    _fail(
                        "cohort_publication_revalidation_failed",
                        "published cohort did not survive immediate deep revalidation",
                        503,
                    )
                if progress is not None:
                    progress(True)
                if capacity_close is not None:
                    capacity_close()
            except BaseException as original:
                cleanup_errors: List[BaseException] = []
                for path, identity in reversed(created):
                    try:
                        if path.exists() or path.is_symlink():
                            _require_path_identity(
                                path,
                                identity,
                                kind="file",
                                code="cohort_publication_rollback_identity_drift",
                            )
                            _guarded_unlink(path)
                        if path.exists() or path.is_symlink():
                            _fail(
                                "cohort_publication_rollback_incomplete",
                                "new cohort publication remains after rollback",
                                503,
                            )
                    except BaseException as cleanup:
                        cleanup_errors.append(cleanup)
                for parent in sorted({path.parent for path, _identity_value in created}):
                    try:
                        _fsync_receipt_directory(parent)
                    except BaseException as cleanup:
                        cleanup_errors.append(cleanup)
                if cleanup_errors:
                    _raise_cleanup_failure(
                        "cohort_publication_rollback_failed",
                        "Wiktionary cohort publication rollback failed",
                        original,
                        cleanup_errors[0],
                    )
                raise
            return published

    def verified_cohort(self, *, deep: bool) -> Optional[Dict[str, Any]]:
        path = self.cohort_receipt_path()
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        inventory = self.verified_inventory(deep=deep)
        if inventory is None:
            _fail("cohort_receipt_invalid", "cohort inventory is unavailable", 503)
        relations = []
        for language in LANGUAGES:
            relation = self.verified_relation(language, deep=deep)
            if relation is None:
                _fail("cohort_receipt_invalid", "cohort relation is unavailable", 503)
            relations.append(relation["receipt_sha256"])
        basis = {
            "schema": self.cohort_receipt_schema,
            **self._receipt_identity(),
            "snapshot_date": SNAPSHOT_DATE,
            "member_count": 18,
            "relation_count": 6,
            "expected_total_bytes": self.expected_total_bytes,
            "observed_total_bytes": self.expected_total_bytes,
            "inventory_sha256": inventory["inventory_sha256"],
            "relation_receipt_sha256s": relations,
            "atomic_18_of_18_closure": True,
            "offline_revalidated": True,
            "verified": True,
            "queryable": False,
            "extraction_eligible": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "rights": _rights_boundary(),
            "truth_boundary": _truth_boundary(),
        }
        if value != {**basis, "receipt_sha256": _digest_json(basis)}:
            _fail("cohort_receipt_invalid", "cohort receipt does not verify", 503)
        return value


def _rights_boundary() -> Dict[str, Any]:
    return {
        "license_plane": "wikimedia_wiktionary_text_sharealike",
        "attribution_required": True,
        "share_alike": True,
        "contributor_history_required": True,
        "additional_attribution_required": True,
        "non_text_media_included": False,
        "export_policy": "conditional_per_record_with_attribution_and_share_alike",
    }


def _truth_boundary() -> Dict[str, Any]:
    return {
        "edition_corpus_is_entry_language": False,
        "source_availability_is_lexical_coverage": False,
        "missing_source_is_lexical_absence": False,
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }


def _production_specs(lock: Mapping[str, Any]) -> Tuple[WiktionaryMemberSpec, ...]:
    digest = str(lock["manifest_sha256"])
    rows: List[WiktionaryMemberSpec] = []
    for row in lock["members"]:
        language = str(row["hapa_language"])
        common = {
            "language": language,
            "source_edition": str(row["source_edition"]),
            "source_lock_sha256": digest,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_schema": SOURCE_LOCK_SCHEMA,
            "relation_id": str(row["member_id"]),
            "xml_filename": str(row["filename"]),
            "xml_source_url": str(row["url"]),
            "xml_expected_bytes": int(row["expected_bytes"]),
            "publisher_sha1": str(row["publisher_sha1"]),
            "dumpstatus_job": str(row["dumpstatus_job"]),
        }
        rows.extend(
            (
                WiktionaryMemberSpec(
                    member_id="wiktionary:%s:%s:dumpstatus" % (language, SNAPSHOT_DATE),
                    filename="dumpstatus.json",
                    source_url=str(row["dumpstatus_url"]),
                    expected_bytes=int(row["dumpstatus_expected_bytes"]),
                    role="dumpstatus_json",
                    expected_sha256=str(row["dumpstatus_sha256"]),
                    **common,
                ),
                WiktionaryMemberSpec(
                    member_id="wiktionary:%s:%s:sha1sums" % (language, SNAPSHOT_DATE),
                    filename="%s-%s-sha1sums.txt"
                    % (row["source_edition"], SNAPSHOT_DATE),
                    source_url=str(row["publisher_digest_url"]),
                    expected_bytes=int(row["publisher_digest_expected_bytes"]),
                    role="publisher_sha1_manifest",
                    expected_sha256=str(row["publisher_digest_sha256"]),
                    **common,
                ),
                WiktionaryMemberSpec(
                    member_id=str(row["member_id"]),
                    filename=str(row["filename"]),
                    source_url=str(row["url"]),
                    expected_bytes=int(row["expected_bytes"]),
                    role="pages_articles_xml_bz2",
                    expected_sha256=None,
                    **common,
                ),
            )
        )
    specs = tuple(rows)
    if (
        len(specs) != EXPECTED_MEMBER_COUNT
        or tuple(item.language for item in specs)
        != tuple(language for language in LANGUAGES for _role in ROLES)
        or tuple(item.role for item in specs) != ROLES * EXPECTED_EDITION_COUNT
        or sum(item.expected_bytes for item in specs) != EXPECTED_TOTAL_BYTES
    ):
        _fail("source_lock_invalid", "production source lock closure drifted", 503)
    return specs


def capacity_receipt_is_live(
    value: Mapping[str, Any], *, at: Optional[datetime] = None
) -> bool:
    if (
        not isinstance(value, Mapping)
        or value.get("schema") != CAPACITY_SCHEMA
        or value.get("append_only_observation") is not True
        or value.get("receipt_sha256") != _receipt_digest(value)
    ):
        return False
    measured = _parse_time(value.get("measured_at"))
    expires = _parse_time(value.get("expires_at"))
    if measured is None or expires is None or expires <= measured:
        return False
    if (expires - measured).total_seconds() > CAPACITY_TTL_SECONDS:
        return False
    instant = at or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return measured <= instant.astimezone(timezone.utc) < expires


def capacity_preflight(
    state_root: Union[str, Path], *, phase: str = "acquire"
) -> Dict[str, Any]:
    bundle = load_source_lock_bundle()
    lock = bundle["wiktionary"]
    if phase not in {"plan", "acquire", "verify"}:
        _fail("capacity_phase_invalid", "capacity phase is invalid")
    root = _canonical_state_root(state_root, create=True)
    vault = WiktionaryStreamingVault(root, _production_specs(lock), create=True)
    caps = lock["capacity"]["caps_bytes"]
    peak = (
        EXPECTED_TOTAL_BYTES + caps["quarantine"] + MAX_CHUNK_BYTES
        if phase in {"plan", "acquire"}
        else MAX_CHUNK_BYTES
    )
    reserve = int(caps["untouched_reserve"])
    usage = shutil.disk_usage(str(root))
    important, important_status = _important_usage_capacity(root)
    if important is not None and important < usage.free:
        important = None
        important_status = {
            **important_status,
            "status": "measurement_inconsistent_below_immediate_free",
        }
    available = max(usage.free, important if important is not None else 0)
    probe = root / (".wiktionary-capacity-" + uuid.uuid4().hex)
    writable = False
    descriptor = -1
    try:
        descriptor = _open_regular(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        _write_all(descriptor, b"hapa-wiktionary-capacity\n")
        os.fsync(descriptor)
        writable = True
    except (OSError, WiktionaryAcquisitionError):
        writable = False
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        _guarded_unlink(probe, missing_ok=True)
    required = peak + reserve
    checks = {
        "state_root_owner_write_probe": writable,
        "source_lock_compressed_total_exact": lock["expected_total_bytes"]
        == EXPECTED_TOTAL_BYTES
        and lock["expected_xml_total_bytes"] == EXPECTED_XML_TOTAL_BYTES
        and lock["custody"]["cohort_total_bytes"] == EXPECTED_TOTAL_BYTES,
        "immediately_free_preserves_untouched_reserve": usage.free >= reserve,
        "available_capacity_covers_phase_peak_plus_reserve": available >= required,
    }
    now = datetime.now(timezone.utc)
    basis = {
        "schema": CAPACITY_SCHEMA,
        "phase": phase,
        "source_lock_id": SOURCE_LOCK_ID,
        "source_lock_schema": SOURCE_LOCK_SCHEMA,
        "source_lock_sha256": lock["manifest_sha256"],
        "synthetic": False,
        "append_only_observation": True,
        "path_disclosed": False,
        "filesystem_device": int(os.stat(str(root)).st_dev),
        "volume_total_bytes": int(usage.total),
        "immediately_free_bytes": int(usage.free),
        "important_usage_available_bytes": important,
        "estimated_reclaimable_bytes": (
            max(0, important - usage.free) if important is not None else None
        ),
        "important_usage_measurement": important_status,
        "build_peak_bytes": int(peak),
        "untouched_reserve_bytes": reserve,
        "required_free_bytes": required,
        "available_for_start_bytes": available,
        "capacity_basis": (
            "macos_important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        ),
        "measured_at": _render_time(now),
        "expires_at": _render_time(now + timedelta(seconds=CAPACITY_TTL_SECONDS)),
        "receipt_ttl_seconds": CAPACITY_TTL_SECONDS,
        "checks": checks,
        "ok": all(checks.values()),
        "result": (
            "capacity_ready_for_attempt_only"
            if all(checks.values())
            else "capacity_blocked"
        ),
        "claim_limit": "capacity_permission_only_not_acquisition_or_extraction_proof",
    }
    receipt = {**basis, "receipt_sha256": _digest_json(basis)}
    path = vault.capacity_receipts / ("capacity-" + receipt["receipt_sha256"] + ".json")
    try:
        _write_json_exclusive(path, receipt)
    except FileExistsError:
        if _read_json(path) != receipt:
            _fail("capacity_receipt_conflict", "capacity receipt conflicts", 409)
    return receipt


class WiktionaryAcquirer:
    """Production facade over only the exact committed 18-member lock."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        create: bool = False,
    ) -> None:
        try:
            self.bundle = load_source_lock_bundle()
        except SourceLockError as exc:
            raise WiktionaryAcquisitionError(
                exc.code, "committed source locks do not verify", 503
            ) from exc
        self.source_lock = self.bundle["wiktionary"]
        self.toolchain_lock = self.bundle["wiktextract"]
        self.specs = _production_specs(self.source_lock)
        self.vault = WiktionaryStreamingVault(
            state_root, self.specs, chunk_bytes=chunk_bytes, create=create
        )

    @staticmethod
    def _transport(allow_network: bool) -> Any:
        if allow_network is not True:
            _fail(
                "network_authority_required",
                "acquisition requires explicit exact locked Wikimedia HTTPS authority",
                409,
            )
        return StrictHTTPSTransport()

    def acquire_member(
        self,
        language: str,
        *,
        allow_network: bool = False,
        byte_budget: int = DEFAULT_STEP_BYTES,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        specs = self.vault.specs_by_language.get(language)
        if specs is None:
            _fail("language_invalid", "language is outside the locked core six")
        spec = next(
            (item for item in specs if self.vault.verified_member(item, deep=False) is None),
            specs[-1],
        )
        return self.acquire_artifact(
            spec.member_id,
            allow_network=allow_network,
            byte_budget=byte_budget,
            progress=progress,
            capacity_close=capacity_close,
        )

    def acquire_artifact(
        self,
        member_id: str,
        *,
        allow_network: bool = False,
        byte_budget: int = DEFAULT_STEP_BYTES,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        spec = self.vault.specs_by_id.get(member_id)
        if spec is None:
            _fail("member_invalid", "member is outside the locked 18-member cohort")
        if spec.role == "pages_articles_xml_bz2":
            for dependency in self.vault.specs_by_language[spec.language][:2]:
                if (
                    self.vault.verified_member(
                        dependency, deep=True, progress=progress
                    )
                    is None
                ):
                    _fail(
                        "publisher_metadata_required",
                        "raw dumpstatus and SHA-1 manifest must verify before XML",
                        409,
                    )
        return self.vault.acquire(
            spec,
            self._transport(allow_network),
            byte_budget=byte_budget,
            progress=progress,
            capacity_close=capacity_close,
        )

    def seal_cohort(
        self,
        *,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        return self.vault.seal_cohort(
            progress=progress, capacity_close=capacity_close
        )

    def verify_cohort(self) -> Dict[str, Any]:
        receipt = self.vault.verified_cohort(deep=True)
        if receipt is None:
            _fail("cohort_not_sealed", "atomic 18-member cohort is not sealed", 409)
        return receipt

    def status(self) -> Dict[str, Any]:
        artifact_rows: Dict[str, List[Dict[str, Any]]] = {language: [] for language in LANGUAGES}
        receipt_members = 0
        partial = 0
        downloaded = 0
        quarantined = 0
        quarantine_names = set()
        if self.vault.quarantine.exists() and not self.vault.quarantine.is_symlink():
            _private_directory(self.vault.quarantine, create=False)
            quarantine_names = {item.name for item in self.vault.quarantine.iterdir()}
        for spec in self.specs:
            receipt = self.vault.verified_member(spec, deep=False)
            partial_bytes = 0
            state = "verified" if receipt is not None else "missing"
            if receipt is not None:
                receipt_members += 1
                downloaded += spec.expected_bytes
                state = "receipt_present"
            else:
                path = self.vault.partial_path(spec)
                if path.exists() or path.is_symlink():
                    descriptor = _open_regular(path, os.O_RDONLY)
                    try:
                        partial_bytes = int(os.fstat(descriptor).st_size)
                    finally:
                        os.close(descriptor)
                    if partial_bytes > spec.expected_bytes:
                        _fail("partial_oversize", "partial exceeds locked member length", 503)
                    state = "partial"
                    partial += 1
                    downloaded += partial_bytes
                elif any(name.startswith(self.vault.spec_id(spec) + "-") for name in quarantine_names):
                    state = "quarantined"
                    quarantined += 1
            artifact_rows[spec.language].append(
                {
                    "member_id": spec.member_id,
                    "role": spec.role,
                    "expected_bytes": spec.expected_bytes,
                    "acquisition_state": state,
                    "partial_bytes": partial_bytes,
                    "receipt_present": receipt is not None,
                    "verified": False,
                    "current_integrity": (
                        "not_recomputed" if receipt is not None else "not_available"
                    ),
                    "local_sha256": receipt.get("local_sha256") if receipt else None,
                    "path_disclosed": False,
                    "url_disclosed": False,
                }
            )
        rows = []
        relation_receipts = 0
        for language in LANGUAGES:
            specs = self.vault.specs_by_language[language]
            artifacts = artifact_rows[language]
            relation = self.vault.verified_relation(language, deep=False)
            if relation is not None:
                relation_receipts += 1
            states = {row["acquisition_state"] for row in artifacts}
            grouped_state = (
                "receipt_present"
                if relation is not None
                else "quarantined"
                if "quarantined" in states
                else "partial"
                if states != {"missing"}
                else "missing"
            )
            xml_spec = specs[2]
            rows.append(
                {
                    "relation_id": xml_spec.relation_id,
                    "language": language,
                    "source_edition": xml_spec.source_edition,
                    "dumpstatus_job": xml_spec.dumpstatus_job,
                    "expected_artifacts": 3,
                    "receipt_artifacts": sum(row["receipt_present"] for row in artifacts),
                    "verified_artifacts": 0,
                    "relation_receipt_present": relation is not None,
                    "relation_verified": False,
                    "current_integrity": (
                        "not_recomputed" if relation is not None else "not_available"
                    ),
                    "relation_receipt_sha256": (
                        relation.get("receipt_sha256") if relation else None
                    ),
                    "expected_bytes": sum(item.expected_bytes for item in specs),
                    "expected_xml_bytes": xml_spec.xml_expected_bytes,
                    "partial_bytes": sum(row["partial_bytes"] for row in artifacts),
                    "acquisition_state": grouped_state,
                    "artifacts": artifacts,
                    "path_disclosed": False,
                    "url_disclosed": False,
                }
            )
        cohort_receipt = self.vault.verified_cohort(deep=False)
        readiness = production_readiness(self, cohort_present=False)
        basis = {
            "ok": True,
            "schema_version": STATUS_SCHEMA,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_sha256": self.source_lock["manifest_sha256"],
            "snapshot_date": SNAPSHOT_DATE,
            "expected_members": len(self.specs),
            "expected_relations": EXPECTED_EDITION_COUNT,
            "receipt_members": receipt_members,
            "relation_receipts": relation_receipts,
            "verified_members": 0,
            "verified_relations": 0,
            "partial_members": partial,
            "quarantined_members": quarantined,
            "missing_members": len(self.specs) - receipt_members - partial - quarantined,
            "expected_total_bytes": EXPECTED_TOTAL_BYTES,
            "expected_metadata_bytes": EXPECTED_METADATA_TOTAL_BYTES,
            "expected_xml_bytes": EXPECTED_XML_TOTAL_BYTES,
            "downloaded_bytes_lower_bound": downloaded,
            "cohort_receipt_present": cohort_receipt is not None,
            "cohort_sealed": False,
            "cohort_receipt_sha256": (
                cohort_receipt.get("receipt_sha256") if cohort_receipt else None
            ),
            "inventory_sha256": (
                cohort_receipt.get("inventory_sha256") if cohort_receipt else None
            ),
            "integrity_evaluation": "receipt_and_length_only_no_current_content_rehash",
            "truth_state": (
                "cohort_receipt_present_current_integrity_not_recomputed"
                if cohort_receipt is not None
                else "partial"
                if downloaded or quarantined
                else "not_started"
            ),
            "network_used_by_status": False,
            "state_mutated_by_status": False,
            "read_only": True,
            "queryable": False,
            "extraction_performed": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "members": rows,
            "rights": _rights_boundary(),
            "truth_boundary": _truth_boundary(),
            "production_readiness": readiness,
        }
        return {**basis, "status_sha256": _digest_json(basis)}


def production_readiness(
    acquirer: WiktionaryAcquirer, *, cohort_present: bool
) -> Dict[str, Any]:
    toolchain = acquirer.toolchain_lock
    toolchain_complete = (
        toolchain.get("execution_eligible") is True
        and isinstance(toolchain.get("wheel_lock"), Mapping)
        and toolchain["wheel_lock"].get("lock_sha256") is not None
        and toolchain.get("runtime", {}).get("runtime_artifact_sha256") is not None
    )
    gates = {
        "exact_source_lock_verified": True,
        "streaming_vault_implemented": True,
        "atomic_18_member_6_relation_cohort_present": cohort_present,
        "exact_offline_wiktextract_toolchain_ready": toolchain_complete,
        "wiktionary_current_builder_ready": False,
        "fresh_phase_capacity_receipt_supplied_by_worker": False,
        "operator_surfaces_evidenced": True,
        "independent_backup_verified": False,
    }
    blockers = [key for key, value in gates.items() if value is not True]
    basis = {
        "schema": READINESS_SCHEMA,
        "ready": not blockers,
        "gates": gates,
        "blockers": blockers,
        "toolchain_debt_codes": [row["code"] for row in toolchain["debts"]],
        "source_bytes_acquired_claimed": cohort_present,
        "extraction_performed": False,
        "queryable": False,
        "accepted_for_teaching": False,
        "claim_limit": "implementation_and_local_receipts_only_not_runtime_or_extraction_proof",
    }
    return {**basis, "readiness_sha256": _digest_json(basis)}


__all__ = [
    "CAPACITY_SCHEMA",
    "COHORT_RECEIPT_SCHEMA",
    "DEFAULT_STEP_BYTES",
    "EXPECTED_EDITION_COUNT",
    "EXPECTED_MEMBER_COUNT",
    "EXPECTED_METADATA_TOTAL_BYTES",
    "EXPECTED_TOTAL_BYTES",
    "EXPECTED_XML_TOTAL_BYTES",
    "FIXTURE_COHORT_RECEIPT_SCHEMA",
    "FIXTURE_INVENTORY_SCHEMA",
    "FIXTURE_LOCK_SHA256",
    "FIXTURE_MEMBER_RECEIPT_SCHEMA",
    "FIXTURE_RELATION_RECEIPT_SCHEMA",
    "FIXTURE_SOURCE_LOCK_ID",
    "FIXTURE_SOURCE_LOCK_SCHEMA",
    "INVENTORY_SCHEMA",
    "LANGUAGES",
    "LOCK_SHA256",
    "MEMBER_RECEIPT_SCHEMA",
    "NETWORK_EXACT_WIKIMEDIA",
    "NETWORK_NONE",
    "PARTIAL_RECEIPT_SCHEMA",
    "RELATION_RECEIPT_SCHEMA",
    "READINESS_SCHEMA",
    "SNAPSHOT_DATE",
    "SOURCE_LOCK_ID",
    "STATUS_SCHEMA",
    "StrictHTTPSTransport",
    "WiktionaryAcquirer",
    "WiktionaryAcquisitionError",
    "WiktionaryMemberSpec",
    "WiktionaryStreamingVault",
    "capacity_preflight",
    "capacity_receipt_is_live",
    "production_readiness",
]
