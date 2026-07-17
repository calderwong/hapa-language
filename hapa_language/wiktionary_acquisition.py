"""Locked, restart-safe acquisition for the six Wiktionary dump members.

This module owns transport and byte custody only.  It accepts no caller URL,
mirror, ``latest`` alias, filename, or destination path.  Production members
come exclusively from the committed 20260701 source lock.  Verified transport
bytes remain non-queryable, unextracted, unbacked-up, and ineligible for Cards.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import socket
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .events import canonical_json
from .source_locks import CORE_LANGUAGES, SourceLockError, load_source_lock_bundle
from .wikidict_current_refresh import _important_usage_capacity


SOURCE_LOCK_ID = "source-lock:wiktionary:core-six:20260701"
SNAPSHOT_DATE = "20260701"
LANGUAGES = tuple(CORE_LANGUAGES)
EXPECTED_MEMBER_COUNT = 6
EXPECTED_TOTAL_BYTES = 2_161_677_694
DEFAULT_CHUNK_BYTES = 1024 * 1024
MAX_CHUNK_BYTES = 8 * 1024 * 1024
DEFAULT_STEP_BYTES = 64 * 1024 * 1024
MAX_RECEIPT_BYTES = 2 * 1024 * 1024
CAPACITY_TTL_SECONDS = 300
NETWORK_NONE = "none"
NETWORK_EXACT_WIKIMEDIA = "allow_exact_locked_wikimedia_https"

MEMBER_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-member.v1"
PARTIAL_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-partial.v1"
QUARANTINE_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-quarantine.v1"
COHORT_RECEIPT_SCHEMA = "hapa.language.wiktionary-acquisition-cohort.v1"
CAPACITY_SCHEMA = "hapa.language.wiktionary-acquisition-capacity.v1"
STATUS_SCHEMA = "hapa.language.wiktionary-acquisition-status.v1"
READINESS_SCHEMA = "hapa.language.wiktionary-production-readiness.v1"

SHA1_RE = __import__("re").compile(r"[0-9a-f]{40}\Z")
SHA256_RE = __import__("re").compile(r"[0-9a-f]{64}\Z")
SAFE_MEMBER_RE = __import__("re").compile(r"wiktionary:[a-z]{2}:20260701:pages-articles\Z")


class WiktionaryAcquisitionError(RuntimeError):
    """Stable failure at the locked acquisition boundary."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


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
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        details = path.lstat()
    except FileNotFoundError:
        _fail("state_root_missing", "state root does not exist", 503)
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail("unsafe_state_root", "state root must be a real owner-held directory", 503)
    if create:
        os.chmod(str(path), 0o700)
    return path


def _private_directory(path: Path, *, create: bool) -> bool:
    try:
        details = path.lstat()
    except FileNotFoundError:
        if not create:
            return False
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
        details = path.lstat()
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail("unsafe_managed_path", "managed path must be a real owner-held directory", 503)
    if create:
        os.chmod(str(path), 0o700)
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
    try:
        descriptor = os.open(str(path), flags, mode)
    except FileExistsError:
        raise
    except OSError as exc:
        raise WiktionaryAcquisitionError(
            "unsafe_managed_file", "managed file is unsafe or unavailable", 503
        ) from exc
    details = os.fstat(descriptor)
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        os.close(descriptor)
        _fail(
            "unsafe_managed_file",
            "managed file must be owner-held, regular, and single-link",
            503,
        )
    return descriptor


def _write_all(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            _fail("write_failed", "managed write made no progress", 503)
        view = view[written:]


def _write_json_exclusive(path: Path, value: Mapping[str, Any]) -> None:
    encoded = (canonical_json(value) + "\n").encode("utf-8")
    if len(encoded) > MAX_RECEIPT_BYTES:
        _fail("receipt_oversize", "receipt exceeds its closed byte ceiling", 503)
    descriptor = _open_regular(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        _write_all(descriptor, encoded)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_replace(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.parent / (".incoming-" + uuid.uuid4().hex)
    _write_json_exclusive(temporary, value)
    os.replace(str(temporary), str(path))


def _read_json(path: Path) -> Dict[str, Any]:
    descriptor = _open_regular(path, os.O_RDONLY)
    try:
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
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise WiktionaryAcquisitionError(
            "receipt_invalid", "managed receipt does not verify", 503
        ) from exc
    finally:
        os.close(descriptor)
    if not isinstance(value, dict) or (canonical_json(value) + "\n").encode("utf-8") != raw:
        _fail("receipt_invalid", "managed receipt is not canonical", 503)
    return value


def _hash_descriptor(descriptor: int, chunk_bytes: int) -> Tuple[int, str, str]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    total = 0
    while True:
        chunk = os.read(descriptor, chunk_bytes)
        if not chunk:
            break
        total += len(chunk)
        sha1.update(chunk)
        sha256.update(chunk)
    return total, sha1.hexdigest(), sha256.hexdigest()


@dataclass(frozen=True)
class WiktionaryMemberSpec:
    member_id: str
    language: str
    source_edition: str
    filename: str
    source_url: str
    expected_bytes: int
    publisher_sha1: str
    source_lock_sha256: str
    synthetic_fixture: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "member_id": self.member_id,
            "language": self.language,
            "source_edition": self.source_edition,
            "filename": self.filename,
            "source_url": self.source_url,
            "expected_bytes": self.expected_bytes,
            "publisher_sha1": self.publisher_sha1,
            "source_lock_sha256": self.source_lock_sha256,
            "synthetic_fixture": self.synthetic_fixture,
        }

    def validate(self) -> None:
        if self.language not in LANGUAGES:
            _fail("member_spec_invalid", "member language is outside the core six")
        if (
            not isinstance(self.expected_bytes, int)
            or isinstance(self.expected_bytes, bool)
            or not 0 < self.expected_bytes <= 8 * 1024 * 1024 * 1024
            or SHA1_RE.fullmatch(self.publisher_sha1) is None
            or SHA256_RE.fullmatch(self.source_lock_sha256) is None
            or "/" in self.filename
            or self.filename in {"", ".", ".."}
        ):
            _fail("member_spec_invalid", "member byte, checksum, or filename pin is invalid")
        if self.synthetic_fixture:
            if not self.source_url.startswith("fixture://"):
                _fail("member_spec_invalid", "synthetic members require fixture URLs")
            return
        expected_filename = "%s-%s-pages-articles.xml.bz2" % (
            self.source_edition,
            SNAPSHOT_DATE,
        )
        expected_url = "https://dumps.wikimedia.org/%s/%s/%s" % (
            self.source_edition,
            SNAPSHOT_DATE,
            expected_filename,
        )
        if (
            SAFE_MEMBER_RE.fullmatch(self.member_id) is None
            or self.member_id != "wiktionary:%s:%s:pages-articles" % (self.language, SNAPSHOT_DATE)
            or self.filename != expected_filename
            or self.source_url != expected_url
            or "/latest/" in self.source_url
            or self.source_lock_sha256
            != "586087d73df7404df4a79408380b6e918cea089abcb9fb7e3ddb57beb744b647"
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

    def open(self, url: str, offset: int) -> StrictHTTPSResponse:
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
        try:
            response = self._opener.open(request, timeout=self.timeout_seconds)
        except WiktionaryAcquisitionError:
            raise
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise WiktionaryAcquisitionError(
                "fetch_failed", "exact locked HTTPS fetch failed", 503
            ) from exc
        return StrictHTTPSResponse(response)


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
            or tuple(item.language for item in normalized) != LANGUAGES
        ):
            _fail(
                "member_spec_invalid",
                "member specs must be the ordered unique core-six closure",
            )
        for item in normalized:
            item.validate()
        self.specs = tuple(normalized)
        self.specs_by_language = {item.language: item for item in normalized}
        self.chunk_bytes = chunk_bytes
        self.state_root = _canonical_state_root(state_root, create=create)
        self.root = self.state_root / "wiktionary-acquisition"
        self.partials = self.root / "partials"
        self.objects = self.root / "objects" / "sha256"
        self.receipts = self.root / "receipts" / "members"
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

    def object_path(self, digest: str) -> Path:
        if SHA256_RE.fullmatch(digest) is None:
            _fail("digest_invalid", "object digest is invalid", 503)
        return self.objects / digest[:2] / digest

    def cohort_receipt_path(self) -> Path:
        digest = self.specs[0].source_lock_sha256
        return self.cohorts / ("cohort-" + digest + ".json")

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

    def _object_facts(self, digest: str, expected_bytes: int, *, deep: bool) -> Tuple[str, str]:
        path = self.object_path(digest)
        descriptor = _open_regular(path, os.O_RDONLY)
        try:
            details = os.fstat(descriptor)
            if details.st_size != expected_bytes:
                _fail("object_integrity_failed", "object length differs from its receipt", 503)
            if deep:
                total, sha1, sha256 = _hash_descriptor(descriptor, self.chunk_bytes)
                if total != expected_bytes or sha256 != digest:
                    _fail("object_integrity_failed", "object content address does not verify", 503)
                return sha1, sha256
        finally:
            os.close(descriptor)
        return "not_recomputed", digest

    def verified_member(
        self, spec: WiktionaryMemberSpec, *, deep: bool = True
    ) -> Optional[Dict[str, Any]]:
        spec.validate()
        path = self.member_receipt_path(spec)
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        expected_fields = {
            "schema",
            "source_lock_id",
            "source_lock_sha256",
            "member",
            "expected_bytes",
            "observed_bytes",
            "publisher_sha1",
            "observed_sha1",
            "local_sha256",
            "object_relpath",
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
            or value.get("schema") != MEMBER_RECEIPT_SCHEMA
            or value.get("source_lock_id") != SOURCE_LOCK_ID
            or value.get("source_lock_sha256") != spec.source_lock_sha256
            or value.get("member") != spec.as_dict()
            or value.get("expected_bytes") != spec.expected_bytes
            or value.get("observed_bytes") != spec.expected_bytes
            or value.get("publisher_sha1") != spec.publisher_sha1
            or value.get("observed_sha1") != spec.publisher_sha1
            or not isinstance(digest, str)
            or SHA256_RE.fullmatch(digest) is None
            or value.get("object_relpath") != "objects/sha256/%s/%s" % (digest[:2], digest)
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
            digest, spec.expected_bytes, deep=deep
        )
        if deep and observed_sha1 != spec.publisher_sha1:
            _fail("member_receipt_invalid", "object differs from publisher SHA-1", 503)
        return value

    def _quarantine_partial(self, spec: WiktionaryMemberSpec, reason: str) -> None:
        partial = self.partial_path(spec)
        partial_receipt = self.partial_receipt_path(spec)
        if not partial.exists() and not partial.is_symlink():
            return
        target = self.quarantine / (
            self.spec_id(spec) + "-" + uuid.uuid4().hex + ".partial"
        )
        os.replace(str(partial), str(target))
        if partial_receipt.exists() and not partial_receipt.is_symlink():
            os.replace(str(partial_receipt), str(target) + ".prior.json")
        basis = {
            "schema": QUARANTINE_RECEIPT_SCHEMA,
            "member_id": spec.member_id,
            "reason": reason,
            "truth_state": "quarantined",
            "queryable": False,
            "promotion_allowed": False,
        }
        record = {**basis, "receipt_sha256": _digest_json(basis)}
        _write_json_exclusive(Path(str(target) + ".json"), record)

    def acquire(
        self,
        spec: WiktionaryMemberSpec,
        transport: Any,
        *,
        byte_budget: int,
    ) -> Dict[str, Any]:
        spec.validate()
        if (
            not isinstance(byte_budget, int)
            or isinstance(byte_budget, bool)
            or not 1 <= byte_budget <= 512 * 1024 * 1024
        ):
            _fail("byte_budget_invalid", "worker byte budget is outside its bound")
        with self._spec_lock(spec):
            existing = self.verified_member(spec, deep=True)
            if existing is not None:
                return existing
            return self._acquire_locked(spec, transport, byte_budget)

    def _acquire_locked(
        self, spec: WiktionaryMemberSpec, transport: Any, byte_budget: int
    ) -> Dict[str, Any]:
        partial = self.partial_path(spec)
        descriptor = _open_regular(partial, os.O_RDWR | os.O_CREAT)
        started = time.monotonic()
        try:
            observed, observed_sha1, observed_sha256 = _hash_descriptor(
                descriptor, self.chunk_bytes
            )
            if observed > spec.expected_bytes:
                _fail("partial_oversize", "partial exceeds the exact member length", 409)
            sha1 = hashlib.sha1()
            sha256 = hashlib.sha256()
            os.lseek(descriptor, 0, os.SEEK_SET)
            while True:
                chunk = os.read(descriptor, self.chunk_bytes)
                if not chunk:
                    break
                sha1.update(chunk)
                sha256.update(chunk)
            if sha1.hexdigest() != observed_sha1 or sha256.hexdigest() != observed_sha256:
                _fail("partial_integrity_failed", "partial hash replay changed", 503)
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining_budget = byte_budget
            if observed < spec.expected_bytes:
                response = transport.open(spec.source_url, observed)
                try:
                    if getattr(response, "url", None) != spec.source_url:
                        _fail("redirect_or_url_drift", "final transport URL differs from the lock", 409)
                    status = getattr(response, "status", None)
                    if observed == 0 and status != 200:
                        _fail("http_status_invalid", "fresh acquisition requires status 200", 409)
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
                    if content_length is not None:
                        try:
                            length = int(content_length)
                        except ValueError as exc:
                            raise WiktionaryAcquisitionError(
                                "content_length_invalid", "Content-Length is not numeric", 409
                            ) from exc
                        if length != spec.expected_bytes - observed:
                            _fail("content_length_invalid", "Content-Length differs from exact remaining bytes", 409)
                    while observed < spec.expected_bytes and remaining_budget > 0:
                        request = min(
                            self.chunk_bytes,
                            spec.expected_bytes - observed,
                            remaining_budget,
                        )
                        chunk = self._read_response(response, request)
                        if not chunk:
                            _fail("stream_truncated", "transport ended before exact bytes", 503)
                        if len(chunk) > request:
                            _fail("stream_overread", "transport exceeded bounded read request", 409)
                        _write_all(descriptor, chunk)
                        sha1.update(chunk)
                        sha256.update(chunk)
                        observed += len(chunk)
                        remaining_budget -= len(chunk)
                        if time.monotonic() - started > 3600:
                            _fail("fetch_deadline_exceeded", "bounded acquisition step exceeded one hour", 503)
                    if observed == spec.expected_bytes:
                        extra = self._read_response(response, 1)
                        if extra:
                            _fail("stream_oversize", "transport supplied bytes beyond the lock", 409)
                finally:
                    if hasattr(response, "close"):
                        response.close()
            os.fsync(descriptor)
            observed_sha1 = sha1.hexdigest()
            observed_sha256 = sha256.hexdigest()
        except Exception as exc:
            try:
                os.fsync(descriptor)
            except OSError:
                pass
            reason = exc.code if isinstance(exc, WiktionaryAcquisitionError) else "acquisition_failed"
            resumable = reason in {
                "fetch_failed",
                "fetch_interrupted",
                "fetch_deadline_exceeded",
                "stream_truncated",
                "acquisition_interrupted",
            }
            os.close(descriptor)
            descriptor = -1
            if not resumable:
                self._quarantine_partial(spec, reason)
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if observed < spec.expected_bytes:
            basis = {
                "schema": PARTIAL_RECEIPT_SCHEMA,
                "member_id": spec.member_id,
                "expected_bytes": spec.expected_bytes,
                "observed_bytes": observed,
                "observed_sha1": observed_sha1,
                "observed_sha256": observed_sha256,
                "verified": False,
                "queryable": False,
                "truth_state": "partial",
            }
            partial_receipt = {**basis, "receipt_sha256": _digest_json(basis)}
            _write_json_replace(self.partial_receipt_path(spec), partial_receipt)
            return partial_receipt
        if observed_sha1 != spec.publisher_sha1:
            self._quarantine_partial(spec, "publisher_sha1_mismatch")
            _fail("publisher_sha1_mismatch", "member differs from publisher SHA-1", 409)
        object_dir = self.objects / observed_sha256[:2]
        _private_directory(object_dir, create=True)
        target = object_dir / observed_sha256
        if target.exists() or target.is_symlink():
            self._object_facts(observed_sha256, spec.expected_bytes, deep=True)
            partial.unlink()
        else:
            os.replace(str(partial), str(target))
            os.chmod(str(target), 0o600)
        basis = {
            "schema": MEMBER_RECEIPT_SCHEMA,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_sha256": spec.source_lock_sha256,
            "member": spec.as_dict(),
            "expected_bytes": spec.expected_bytes,
            "observed_bytes": observed,
            "publisher_sha1": spec.publisher_sha1,
            "observed_sha1": observed_sha1,
            "local_sha256": observed_sha256,
            "object_relpath": "objects/sha256/%s/%s" % (
                observed_sha256[:2],
                observed_sha256,
            ),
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
            _write_json_exclusive(path, receipt)
        except FileExistsError:
            if self.verified_member(spec, deep=True) != receipt:
                _fail("member_receipt_conflict", "immutable member receipt conflicts", 409)
        try:
            self.partial_receipt_path(spec).unlink()
        except FileNotFoundError:
            pass
        return receipt

    def seal_cohort(self) -> Dict[str, Any]:
        self.ensure_roots()
        members = []
        for spec in self.specs:
            receipt = self.verified_member(spec, deep=True)
            if receipt is None:
                _fail("cohort_incomplete", "all six exact members must verify before closure", 409)
            members.append(
                {
                    "member_id": spec.member_id,
                    "language": spec.language,
                    "expected_bytes": spec.expected_bytes,
                    "publisher_sha1": spec.publisher_sha1,
                    "local_sha256": receipt["local_sha256"],
                    "member_receipt_sha256": receipt["receipt_sha256"],
                }
            )
        basis = {
            "schema": COHORT_RECEIPT_SCHEMA,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_sha256": self.specs[0].source_lock_sha256,
            "snapshot_date": SNAPSHOT_DATE,
            "member_count": len(members),
            "expected_total_bytes": sum(item.expected_bytes for item in self.specs),
            "observed_total_bytes": sum(item["expected_bytes"] for item in members),
            "members": members,
            "atomic_six_of_six_closure": len(members) == EXPECTED_MEMBER_COUNT,
            "verified": True,
            "queryable": False,
            "extraction_eligible": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "rights": _rights_boundary(),
            "truth_boundary": _truth_boundary(),
        }
        receipt = {**basis, "receipt_sha256": _digest_json(basis)}
        path = self.cohort_receipt_path()
        try:
            _write_json_exclusive(path, receipt)
        except FileExistsError:
            if self.verified_cohort(deep=True) != receipt:
                _fail("cohort_receipt_conflict", "immutable cohort receipt conflicts", 409)
        return receipt

    def verified_cohort(self, *, deep: bool) -> Optional[Dict[str, Any]]:
        path = self.cohort_receipt_path()
        if not path.exists() and not path.is_symlink():
            return None
        value = _read_json(path)
        if (
            value.get("schema") != COHORT_RECEIPT_SCHEMA
            or value.get("source_lock_id") != SOURCE_LOCK_ID
            or value.get("source_lock_sha256") != self.specs[0].source_lock_sha256
            or value.get("snapshot_date") != SNAPSHOT_DATE
            or value.get("member_count") != len(self.specs)
            or value.get("expected_total_bytes") != sum(item.expected_bytes for item in self.specs)
            or value.get("observed_total_bytes") != value.get("expected_total_bytes")
            or value.get("atomic_six_of_six_closure") is not True
            or value.get("verified") is not True
            or value.get("queryable") is not False
            or value.get("extraction_eligible") is not False
            or value.get("backup_verified") is not False
            or value.get("promotion_allowed") is not False
            or value.get("rights") != _rights_boundary()
            or value.get("truth_boundary") != _truth_boundary()
            or value.get("receipt_sha256") != _receipt_digest(value)
            or not isinstance(value.get("members"), list)
            or len(value["members"]) != len(self.specs)
        ):
            _fail("cohort_receipt_invalid", "cohort receipt does not verify", 503)
        expected_rows = []
        for spec in self.specs:
            member = self.verified_member(spec, deep=deep)
            if member is None:
                _fail("cohort_receipt_invalid", "cohort member is unavailable", 503)
            expected_rows.append(
                {
                    "member_id": spec.member_id,
                    "language": spec.language,
                    "expected_bytes": spec.expected_bytes,
                    "publisher_sha1": spec.publisher_sha1,
                    "local_sha256": member["local_sha256"],
                    "member_receipt_sha256": member["receipt_sha256"],
                }
            )
        if value["members"] != expected_rows:
            _fail("cohort_receipt_invalid", "cohort member closure drifted", 503)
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
    specs = tuple(
        WiktionaryMemberSpec(
            member_id=str(row["member_id"]),
            language=str(row["hapa_language"]),
            source_edition=str(row["source_edition"]),
            filename=str(row["filename"]),
            source_url=str(row["url"]),
            expected_bytes=int(row["expected_bytes"]),
            publisher_sha1=str(row["publisher_sha1"]),
            source_lock_sha256=digest,
        )
        for row in lock["members"]
    )
    if (
        len(specs) != EXPECTED_MEMBER_COUNT
        or tuple(item.language for item in specs) != LANGUAGES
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
        caps["compressed_source"] + caps["quarantine"] + MAX_CHUNK_BYTES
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
        try:
            probe.unlink()
        except FileNotFoundError:
            pass
    required = peak + reserve
    checks = {
        "state_root_owner_write_probe": writable,
        "source_lock_compressed_total_exact": lock["expected_total_bytes"]
        == EXPECTED_TOTAL_BYTES,
        "immediately_free_preserves_untouched_reserve": usage.free >= reserve,
        "available_capacity_covers_phase_peak_plus_reserve": available >= required,
    }
    now = datetime.now(timezone.utc)
    basis = {
        "schema": CAPACITY_SCHEMA,
        "phase": phase,
        "source_lock_id": SOURCE_LOCK_ID,
        "source_lock_sha256": lock["manifest_sha256"],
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
    """Production facade over only the exact committed six-member lock."""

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
    ) -> Dict[str, Any]:
        spec = self.vault.specs_by_language.get(language)
        if spec is None:
            _fail("language_invalid", "language is outside the locked core six")
        return self.vault.acquire(
            spec,
            self._transport(allow_network),
            byte_budget=byte_budget,
        )

    def seal_cohort(self) -> Dict[str, Any]:
        return self.vault.seal_cohort()

    def verify_cohort(self) -> Dict[str, Any]:
        receipt = self.vault.verified_cohort(deep=True)
        if receipt is None:
            _fail("cohort_not_sealed", "atomic six-member cohort is not sealed", 409)
        return receipt

    def status(self) -> Dict[str, Any]:
        rows = []
        verified = 0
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
                verified += 1
                downloaded += spec.expected_bytes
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
            rows.append(
                {
                    "member_id": spec.member_id,
                    "language": spec.language,
                    "source_edition": spec.source_edition,
                    "expected_bytes": spec.expected_bytes,
                    "acquisition_state": state,
                    "partial_bytes": partial_bytes,
                    "verified": receipt is not None,
                    "local_sha256": receipt.get("local_sha256") if receipt else None,
                    "publisher_sha1_verified": receipt is not None,
                    "path_disclosed": False,
                    "url_disclosed": False,
                }
            )
        cohort = self.vault.verified_cohort(deep=False)
        readiness = production_readiness(self, cohort_present=cohort is not None)
        basis = {
            "ok": True,
            "schema_version": STATUS_SCHEMA,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_sha256": self.source_lock["manifest_sha256"],
            "snapshot_date": SNAPSHOT_DATE,
            "expected_members": len(self.specs),
            "verified_members": verified,
            "partial_members": partial,
            "quarantined_members": quarantined,
            "missing_members": len(self.specs) - verified - partial - quarantined,
            "expected_total_bytes": EXPECTED_TOTAL_BYTES,
            "downloaded_bytes_lower_bound": downloaded,
            "cohort_sealed": cohort is not None,
            "cohort_receipt_sha256": cohort.get("receipt_sha256") if cohort else None,
            "truth_state": (
                "verified_source_cohort"
                if cohort is not None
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
        "atomic_six_member_cohort_present": cohort_present,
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
    "EXPECTED_MEMBER_COUNT",
    "EXPECTED_TOTAL_BYTES",
    "LANGUAGES",
    "MEMBER_RECEIPT_SCHEMA",
    "NETWORK_EXACT_WIKIMEDIA",
    "NETWORK_NONE",
    "PARTIAL_RECEIPT_SCHEMA",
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
