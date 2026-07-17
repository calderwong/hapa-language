"""Device-scoped capacity reservations for large local data operations.

The coordinator is deliberately separate from any one builder.  Every
admission is serialized through an owner-private per-device lock and appended
to a hash-chained ledger.  Long-running callers hold a renewable lease bound
to the current boot and exact process start marker, so expired, crashed,
rebooted, and PID-reused holders can be recovered without guessing.

Canonical data never lives here.  This ledger is coordination evidence only;
status projections redact paths, process identifiers, start markers, and raw
idempotency keys.
"""

from __future__ import annotations

import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple, Union

from .events import canonical_json


LEDGER_SCHEMA = "hapa.language.capacity-reservation-event.v1"
APPEND_INTENT_SCHEMA = "hapa.language.capacity-ledger-append-intent.v1"
RECEIPT_SCHEMA = "hapa.language.capacity-reservation-receipt.v1"
STATUS_SCHEMA = "hapa.language.capacity-reservation-status.v1"
DEFAULT_LEASE_SECONDS = 300
MIN_LEASE_SECONDS = 3
MAX_LEASE_SECONDS = 3600
MAX_EVENT_BYTES = 128 * 1024
MAX_LEDGER_BYTES = 256 * 1024 * 1024
MAX_EVENTS = 1_000_000
MAX_RUNTIME_RESERVE_GUARD_BYTES = 8 * 1024 * 1024 * 1024
CAPACITY_CONTROL_ENV = "HAPA_LANGUAGE_CAPACITY_CONTROL_ROOT"
DEFAULT_CAPACITY_CONTROL_DIRECTORY = ".hapa-language-capacity-control"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class CapacityReservationError(RuntimeError):
    """Stable fail-closed error from the shared capacity coordinator."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> None:
    raise CapacityReservationError(code, message)


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        _fail("capacity_ledger_tampered", "ledger timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise CapacityReservationError(
            "capacity_ledger_tampered", "ledger timestamp is invalid"
        ) from exc
    if parsed.tzinfo is None:
        _fail("capacity_ledger_tampered", "ledger timestamp is invalid")
    return parsed.astimezone(timezone.utc)


def _reject_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("capacity_ledger_tampered", "ledger event has a duplicate field")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _token(value: Any, field: str) -> str:
    if not isinstance(value, str) or _TOKEN_RE.fullmatch(value) is None:
        _fail("capacity_request_invalid", "%s is invalid" % field)
    return value


def _nonnegative(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail("capacity_request_invalid", "%s must be a nonnegative integer" % field)
    return value


def _reserve_guard(untouched_reserve_bytes: int) -> int:
    """Leave one-eighth (capped at 8 GiB) to stop before the hard floor."""

    if untouched_reserve_bytes <= 0:
        return 0
    return min(
        MAX_RUNTIME_RESERVE_GUARD_BYTES,
        max(1, untouched_reserve_bytes // 8),
    )


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def capacity_control_root(
    override: Optional[Union[str, Path]] = None,
) -> Path:
    """Return the one stable, replace-safe Hapa capacity control root.

    The path is resolved but not created. Mutating coordinators pass
    ``create_registry=True``; status readers leave an absent root absent.
    An explicit argument wins over the process-wide deployment override.
    """

    configured: Union[str, Path]
    if override is not None:
        configured = override
    else:
        configured = os.environ.get(CAPACITY_CONTROL_ENV) or (
            Path.home() / DEFAULT_CAPACITY_CONTROL_DIRECTORY
        )
    return Path(os.path.abspath(os.fspath(Path(configured).expanduser())))


def _boot_marker() -> str:
    """Return a stable opaque marker for the current kernel boot."""

    linux = Path("/proc/sys/kernel/random/boot_id")
    try:
        value = linux.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        value = ""
    if value:
        return "linux:" + value
    if sys.platform == "darwin":
        try:
            completed = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "kern.boottime"],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            value = completed.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            value = ""
        if value:
            return "darwin:" + hashlib.sha256(value.encode("utf-8")).hexdigest()
    # time.time - monotonic is the kernel boot epoch on supported Python hosts.
    # Rounding to the nearest minute keeps the marker stable across clock-read
    # jitter while remaining different after a reboot.
    epoch = int(round((time.time() - time.monotonic()) / 60.0) * 60)
    return "fallback:%d" % epoch


def _process_start_marker(pid: int) -> Optional[str]:
    """Return a stable process-start marker, or ``None`` when PID is absent."""

    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    proc = Path("/proc") / str(pid) / "stat"
    try:
        raw = proc.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raw = ""
    if raw:
        # The command name is parenthesized and may contain spaces.  Field 22
        # (starttime) is the twentieth token after the final right parenthesis.
        boundary = raw.rfind(")")
        tail = raw[boundary + 2 :].split() if boundary >= 0 else []
        if len(tail) >= 20 and tail[19].isdigit():
            return "proc-start-ticks:" + tail[19]
    if sys.platform == "darwin":
        # proc_pidinfo exposes microsecond process start identity.  The
        # second-resolution `ps lstart` representation is not sufficient to
        # distinguish rapid PID reuse, so Darwin fails closed if libproc is
        # unavailable rather than weakening the lease identity.
        class ProcBSDInfo(ctypes.Structure):
            _fields_ = [
                ("pbi_flags", ctypes.c_uint32),
                ("pbi_status", ctypes.c_uint32),
                ("pbi_xstatus", ctypes.c_uint32),
                ("pbi_pid", ctypes.c_uint32),
                ("pbi_ppid", ctypes.c_uint32),
                ("pbi_uid", ctypes.c_uint32),
                ("pbi_gid", ctypes.c_uint32),
                ("pbi_ruid", ctypes.c_uint32),
                ("pbi_rgid", ctypes.c_uint32),
                ("pbi_svuid", ctypes.c_uint32),
                ("pbi_svgid", ctypes.c_uint32),
                ("rfu_1", ctypes.c_uint32),
                ("pbi_comm", ctypes.c_char * 16),
                ("pbi_name", ctypes.c_char * 32),
                ("pbi_nfiles", ctypes.c_uint32),
                ("pbi_pgid", ctypes.c_uint32),
                ("pbi_pjobc", ctypes.c_uint32),
                ("e_tdev", ctypes.c_uint32),
                ("e_tpgid", ctypes.c_uint32),
                ("pbi_nice", ctypes.c_int32),
                ("pbi_start_tvsec", ctypes.c_uint64),
                ("pbi_start_tvusec", ctypes.c_uint64),
            ]

        try:
            library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            function = library.proc_pidinfo
            function.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint64,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            function.restype = ctypes.c_int
            value = ProcBSDInfo()
            observed = function(
                pid, 3, 0, ctypes.byref(value), ctypes.sizeof(value)
            )
        except (AttributeError, OSError, ValueError):
            return None
        if (
            observed != ctypes.sizeof(value)
            or int(value.pbi_pid) != pid
            or int(value.pbi_start_tvsec) <= 0
        ):
            return None
        return "darwin-proc-start:%d.%06d" % (
            int(value.pbi_start_tvsec),
            int(value.pbi_start_tvusec),
        )
    try:
        completed = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", str(pid)],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = completed.stdout.strip()
    if completed.returncode != 0 or not value:
        return None
    return "ps-lstart:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _important_usage_capacity(path: Path) -> Tuple[Optional[int], Dict[str, Any]]:
    provider = "Foundation.NSURLVolumeAvailableCapacityForImportantUsageKey"
    if sys.platform != "darwin":
        return None, {"status": "unsupported_platform", "provider": None}
    try:
        from Foundation import (  # type: ignore[import-not-found]
            NSURL,
            NSURLVolumeAvailableCapacityForImportantUsageKey,
        )
    except Exception:
        return None, {"status": "provider_unavailable", "provider": provider}
    try:
        url = NSURL.fileURLWithPath_(str(path))
        values, error = url.resourceValuesForKeys_error_(
            [NSURLVolumeAvailableCapacityForImportantUsageKey], None
        )
        raw = (
            values.get(NSURLVolumeAvailableCapacityForImportantUsageKey)
            if values is not None and error is None
            else None
        )
        value = int(raw) if raw is not None else 0
    except Exception:
        return None, {"status": "measurement_unavailable", "provider": provider}
    if value <= 0:
        return None, {"status": "measurement_unavailable", "provider": provider}
    return value, {"status": "measured", "provider": provider}


def _default_capacity_probe(path: Path) -> Dict[str, Any]:
    usage = shutil.disk_usage(str(path))
    important, measurement = _important_usage_capacity(path)
    if important is not None and important < usage.free:
        important = None
        measurement = {
            **measurement,
            "status": "measurement_inconsistent_below_immediate_free",
        }
    return {
        "volume_total_bytes": int(usage.total),
        "immediately_free_bytes": int(usage.free),
        "important_usage_available_bytes": important,
        "estimated_reclaimable_bytes": (
            max(0, important - usage.free) if important is not None else None
        ),
        "important_usage_measurement": measurement,
    }


def _existing_real_directory(value: Union[str, Path]) -> Path:
    requested = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    _reject_symlink_ancestors(requested)
    try:
        details = requested.lstat()
    except FileNotFoundError as exc:
        raise CapacityReservationError(
            "capacity_path_missing", "capacity coordination root is absent"
        ) from exc
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail(
            "capacity_path_unsafe",
            "capacity coordination root must be a real owner-held directory",
        )
    return Path(os.path.realpath(str(requested)))


def _target_anchor(value: Union[str, Path]) -> Path:
    requested = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    _reject_symlink_ancestors(requested)
    candidate = requested
    while not candidate.exists() and not candidate.is_symlink():
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    try:
        details = candidate.lstat()
    except FileNotFoundError as exc:
        raise CapacityReservationError(
            "capacity_target_missing", "capacity target has no existing ancestor"
        ) from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        _fail(
            "capacity_target_unsafe",
            "capacity target must resolve through a real directory",
        )
    return Path(os.path.realpath(str(candidate)))


def _reject_symlink_ancestors(path: Path) -> None:
    """Reject any existing symbolic-link component without resolving it."""

    # Darwin exposes /var, /tmp, and /etc as fixed root-level compatibility
    # links into /private.  Normalize only those OS-owned aliases; any other
    # existing symbolic-link component remains forbidden.
    if sys.platform == "darwin" and len(path.parts) > 1:
        aliases = {"var", "tmp", "etc"}
        if path.parts[1] in aliases:
            path = Path("/private").joinpath(*path.parts[1:])
    parts = path.parts
    if not parts:
        _fail("capacity_path_unsafe", "capacity path is invalid")
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            details = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(details.st_mode):
            _fail(
                "capacity_path_unsafe",
                "capacity paths cannot traverse symbolic links",
            )


def _private_directory(path: Path, *, create: bool) -> Optional[Path]:
    created = False
    if not path.exists() and not path.is_symlink():
        if not create:
            return None
        try:
            path.mkdir(mode=0o700)
            created = True
        except FileExistsError:
            pass
    try:
        if created:
            os.chmod(str(path), 0o700)
        details = path.lstat()
    except FileNotFoundError:
        return None
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        or stat.S_IMODE(details.st_mode) != 0o700
    ):
        _fail(
            "capacity_ledger_unsafe",
            "capacity ledger directories must be owner-private real directories",
        )
    return path


def _safe_regular(path: Path, *, create: bool) -> Optional[int]:
    flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    if create:
        flags |= os.O_CREAT
    try:
        descriptor = os.open(str(path), flags, 0o600)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CapacityReservationError(
            "capacity_ledger_unsafe", "capacity ledger control file is unsafe"
        ) from exc
    try:
        details = os.fstat(descriptor)
        named = path.lstat()
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (details.st_dev, details.st_ino) != (named.st_dev, named.st_ino)
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
            or stat.S_IMODE(details.st_mode) != 0o600
        ):
            _fail(
                "capacity_ledger_unsafe",
                "capacity ledger control files must be owner-private single-link files",
            )
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _fsync_control_directory(path: Path) -> None:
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
            _fail(
                "capacity_ledger_unsafe",
                "capacity ledger parent is not a real directory",
            )
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_all_at(descriptor: int, value: bytes) -> None:
    offset = 0
    while offset < len(value):
        written = os.pwrite(descriptor, value[offset:], offset)
        if written <= 0:
            _fail(
                "capacity_ledger_intent_write_failed",
                "capacity append intent write stalled",
            )
        offset += written


class CapacityReservationCoordinator:
    """Atomic, append-only reservation coordinator shared by data operations."""

    def __init__(
        self,
        registry_root: Union[str, Path],
        *,
        create_registry: bool = False,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        now: Callable[[], datetime] = _now_utc,
        boot_marker: Callable[[], str] = _boot_marker,
        process_start_marker: Callable[[int], Optional[str]] = _process_start_marker,
        capacity_probe: Callable[[Path], Mapping[str, Any]] = _default_capacity_probe,
        pid: Optional[int] = None,
    ) -> None:
        requested_registry = Path(
            os.path.abspath(os.fspath(Path(registry_root).expanduser()))
        )
        _reject_symlink_ancestors(requested_registry)
        if requested_registry.exists() or requested_registry.is_symlink():
            self.registry_root = _existing_real_directory(requested_registry)
        elif create_registry:
            _existing_real_directory(requested_registry.parent)
            created_registry = _private_directory(
                requested_registry, create=True
            )
            assert created_registry is not None
            self.registry_root = created_registry
        else:
            # Read-only status must not create even the control root.
            self.registry_root = requested_registry
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int)
            or not MIN_LEASE_SECONDS <= lease_seconds <= MAX_LEASE_SECONDS
        ):
            _fail("capacity_request_invalid", "lease duration is outside protocol bounds")
        self.lease_seconds = lease_seconds
        self._now = now
        self._boot_marker_provider = boot_marker
        self._process_marker_provider = process_start_marker
        self._capacity_probe = capacity_probe
        self._pid = int(os.getpid() if pid is None else pid)

    @property
    def process_identity(self) -> Dict[str, Any]:
        marker = self._process_marker_provider(self._pid)
        boot = self._boot_marker_provider()
        if not isinstance(marker, str) or not marker or not isinstance(boot, str) or not boot:
            _fail(
                "capacity_process_identity_unavailable",
                "exact process and boot identity could not be measured",
            )
        return {
            "pid": self._pid,
            "process_start_marker": marker,
            "boot_marker": boot,
        }

    @staticmethod
    def _device(anchor: Path) -> Dict[str, Any]:
        details = anchor.stat()
        device = int(details.st_dev)
        key = hashlib.sha256(("filesystem-device:%d" % device).encode("ascii")).hexdigest()
        return {"filesystem_device": device, "device_key": key}

    def _paths(
        self, target_path: Union[str, Path], *, create: bool
    ) -> Tuple[Path, Dict[str, Any], Optional[Path], Optional[Path]]:
        anchor = _target_anchor(target_path)
        device = self._device(anchor)
        base = self.registry_root / "capacity-reservations"
        base_path = _private_directory(base, create=create)
        if base_path is None:
            return anchor, device, None, None
        devices = _private_directory(base_path / "devices", create=create)
        if devices is None:
            return anchor, device, None, None
        device_root = _private_directory(
            devices / ("device-" + str(device["device_key"])), create=create
        )
        if device_root is None:
            return anchor, device, None, None
        return anchor, device, device_root / "ledger.lock", device_root / "events.jsonl"

    @contextmanager
    def _locked(
        self, target_path: Union[str, Path], *, create: bool
    ) -> Iterator[Tuple[Path, Dict[str, Any], Optional[Path]]]:
        anchor, device, lock_path, ledger_path = self._paths(
            target_path, create=create
        )
        if lock_path is None:
            yield anchor, device, None
            return
        descriptor = _safe_regular(lock_path, create=create)
        if descriptor is None:
            if ledger_path is not None and (
                ledger_path.exists() or ledger_path.is_symlink()
            ):
                _fail(
                    "capacity_ledger_unsafe",
                    "capacity ledger lock is missing beside an existing ledger",
                )
            yield anchor, device, None
            return
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield anchor, device, ledger_path
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @staticmethod
    def _event_digest(value: Mapping[str, Any]) -> str:
        return _sha256_json(
            {key: item for key, item in value.items() if key != "event_sha256"}
        )

    @staticmethod
    def _append_intent_path(path: Path) -> Path:
        return path.with_name(path.name + ".append-intent.json")

    @staticmethod
    def _read_descriptor_bytes(descriptor: int, ceiling: int) -> bytes:
        os.lseek(descriptor, 0, os.SEEK_SET)
        raw = bytearray()
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, ceiling + 1 - len(raw)))
            if not chunk:
                return bytes(raw)
            raw.extend(chunk)
            if len(raw) > ceiling:
                _fail(
                    "capacity_ledger_oversize",
                    "capacity ledger control evidence exceeds its byte ceiling",
                )

    def _write_append_intent(
        self,
        path: Path,
        *,
        device: Mapping[str, Any],
        prior_bytes: int,
        prior_ledger_sha256: str,
        prior_event_sha256: Optional[str],
        event: Mapping[str, Any],
    ) -> Tuple[Path, Tuple[int, int]]:
        intent_path = self._append_intent_path(path)
        if intent_path.exists() or intent_path.is_symlink():
            _fail(
                "capacity_ledger_recovery_required",
                "a prior append intent must be reconciled before another append",
            )
        basis = {
            "schema": APPEND_INTENT_SCHEMA,
            "device": dict(device),
            "prior_bytes": prior_bytes,
            "prior_ledger_sha256": prior_ledger_sha256,
            "prior_event_sha256": prior_event_sha256,
            "event": dict(event),
        }
        intent = {**basis, "intent_sha256": _sha256_json(basis)}
        raw = (canonical_json(intent) + "\n").encode("utf-8")
        if len(raw) > MAX_EVENT_BYTES * 2:
            _fail(
                "capacity_ledger_intent_oversize",
                "capacity append intent exceeds its byte ceiling",
            )
        temporary = path.parent / (
            ".capacity-append-intent-stage-" + uuid.uuid4().hex
        )
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        descriptor = -1
        identity: Optional[Tuple[int, int]] = None
        published = False
        try:
            descriptor = os.open(str(temporary), flags, 0o600)
            details = os.fstat(descriptor)
            if (
                not stat.S_ISREG(details.st_mode)
                or details.st_nlink != 1
                or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
            ):
                _fail(
                    "capacity_ledger_unsafe",
                    "capacity append intent stage is unsafe",
                )
            identity = (int(details.st_dev), int(details.st_ino))
            _write_all_at(descriptor, raw)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            # Hard-link publication is no-replace.  Even a same-UID actor
            # racing the private control directory cannot have its file
            # overwritten by recovery setup.
            os.link(str(temporary), str(intent_path), follow_symlinks=False)
            published = True
            current = intent_path.lstat()
            if identity != (int(current.st_dev), int(current.st_ino)):
                _fail(
                    "capacity_ledger_intent_identity_drift",
                    "capacity append intent identity changed during publication",
                )
            _fsync_control_directory(path.parent)
            staged = temporary.lstat()
            if identity != (int(staged.st_dev), int(staged.st_ino)):
                _fail(
                    "capacity_ledger_intent_identity_drift",
                    "capacity append intent stage identity changed",
                )
            temporary.unlink()
            _fsync_control_directory(path.parent)
            return intent_path, identity
        except BaseException as original:
            cleanup: Optional[BaseException] = None
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except BaseException as exc:
                    cleanup = exc
            for candidate, attempt_owned in (
                (intent_path, published),
                (temporary, True),
            ):
                if not attempt_owned:
                    continue
                try:
                    current = candidate.lstat()
                except FileNotFoundError:
                    continue
                try:
                    if identity != (int(current.st_dev), int(current.st_ino)):
                        _fail(
                            "capacity_ledger_intent_cleanup_refused",
                            "capacity append intent cleanup identity drifted",
                        )
                    candidate.unlink()
                except BaseException as exc:
                    if cleanup is None:
                        cleanup = exc
            try:
                _fsync_control_directory(path.parent)
            except BaseException as exc:
                if cleanup is None:
                    cleanup = exc
            if cleanup is not None:
                error = CapacityReservationError(
                    "capacity_ledger_intent_cleanup_failed",
                    "capacity append intent publication did not roll back exactly",
                )
                error.original_error_code = getattr(  # type: ignore[attr-defined]
                    original, "code", type(original).__name__
                )
                error.cleanup_evidence = {  # type: ignore[attr-defined]
                    "status": "failed",
                    "cleanup_error": getattr(
                        cleanup, "code", type(cleanup).__name__
                    ),
                }
                raise error from original
            raise

    @staticmethod
    def _clear_append_intent(
        intent_path: Path, identity: Tuple[int, int]
    ) -> None:
        try:
            details = intent_path.lstat()
        except FileNotFoundError:
            _fail(
                "capacity_ledger_recovery_failed",
                "capacity append intent disappeared before durable cleanup",
            )
        if (
            stat.S_ISLNK(details.st_mode)
            or not stat.S_ISREG(details.st_mode)
            or (int(details.st_dev), int(details.st_ino)) != identity
        ):
            _fail(
                "capacity_ledger_recovery_failed",
                "capacity append intent cleanup identity drifted",
            )
        intent_path.unlink()
        _fsync_control_directory(intent_path.parent)

    def _repair_pending_append(
        self, path: Path, device: Mapping[str, Any]
    ) -> None:
        intent_path = self._append_intent_path(path)
        if not intent_path.exists() and not intent_path.is_symlink():
            return
        descriptor = _safe_regular(intent_path, create=False)
        if descriptor is None:
            _fail(
                "capacity_ledger_recovery_failed",
                "capacity append intent is unavailable",
            )
        try:
            details = os.fstat(descriptor)
            identity = (int(details.st_dev), int(details.st_ino))
            raw_intent = self._read_descriptor_bytes(
                descriptor, MAX_EVENT_BYTES * 2
            )
        finally:
            os.close(descriptor)
        try:
            intent = json.loads(
                raw_intent.decode("utf-8"),
                object_pairs_hook=_reject_pairs,
                parse_constant=_reject_constant,
            )
        except CapacityReservationError:
            raise
        except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise CapacityReservationError(
                "capacity_ledger_tampered",
                "capacity append intent is invalid JSON",
            ) from exc
        required = {
            "schema",
            "device",
            "prior_bytes",
            "prior_ledger_sha256",
            "prior_event_sha256",
            "event",
            "intent_sha256",
        }
        if not isinstance(intent, dict) or set(intent) != required:
            _fail(
                "capacity_ledger_tampered",
                "capacity append intent fields are invalid",
            )
        basis = {key: value for key, value in intent.items() if key != "intent_sha256"}
        prior_bytes = intent.get("prior_bytes")
        prior_digest = intent.get("prior_ledger_sha256")
        event = intent.get("event")
        if (
            intent.get("schema") != APPEND_INTENT_SCHEMA
            or intent.get("device") != dict(device)
            or isinstance(prior_bytes, bool)
            or not isinstance(prior_bytes, int)
            or prior_bytes < 0
            or not isinstance(prior_digest, str)
            or _DIGEST_RE.fullmatch(prior_digest) is None
            or not isinstance(event, dict)
            or intent.get("intent_sha256") != _sha256_json(basis)
            or event.get("device") != dict(device)
            or event.get("sequence") is None
            or event.get("previous_event_sha256")
            != intent.get("prior_event_sha256")
            or event.get("event_sha256") != self._event_digest(event)
        ):
            _fail(
                "capacity_ledger_tampered",
                "capacity append intent does not verify",
            )
        event_raw = (canonical_json(event) + "\n").encode("utf-8")
        ledger_descriptor = _safe_regular(path, create=False)
        if ledger_descriptor is None:
            if prior_bytes != 0 or prior_digest != hashlib.sha256(b"").hexdigest():
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger disappeared beside a nonempty append intent",
                )
            self._clear_append_intent(intent_path, identity)
            return
        try:
            raw_ledger = self._read_descriptor_bytes(
                ledger_descriptor, MAX_LEDGER_BYTES
            )
            if len(raw_ledger) < prior_bytes:
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger is shorter than its append intent boundary",
                )
            prefix = raw_ledger[:prior_bytes]
            suffix = raw_ledger[prior_bytes:]
            if hashlib.sha256(prefix).hexdigest() != prior_digest:
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger prefix differs from its append intent",
                )
            if suffix == event_raw:
                # The exact candidate reached the ledger.  Finish durability;
                # a retry will project it as committed truth.
                os.fsync(ledger_descriptor)
            elif event_raw.startswith(suffix):
                # Only an exact prefix of the durable candidate is repairable.
                # Arbitrary suffix bytes remain tamper and are never truncated.
                os.ftruncate(ledger_descriptor, prior_bytes)
                os.fsync(ledger_descriptor)
            else:
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger suffix is not the pending append candidate",
                )
        except CapacityReservationError:
            raise
        except OSError as exc:
            raise CapacityReservationError(
                "capacity_ledger_recovery_failed",
                "capacity append intent could not be repaired durably",
            ) from exc
        finally:
            os.close(ledger_descriptor)
        self._clear_append_intent(intent_path, identity)

    def _read_events(self, path: Optional[Path], device: Mapping[str, Any]) -> List[Dict[str, Any]]:
        if path is None:
            return []
        self._repair_pending_append(path, device)
        if not path.exists() and not path.is_symlink():
            return []
        descriptor = _safe_regular(path, create=False)
        if descriptor is None:
            return []
        try:
            details = os.fstat(descriptor)
            if details.st_size > MAX_LEDGER_BYTES:
                _fail("capacity_ledger_oversize", "capacity ledger exceeds its byte ceiling")
            raw = bytearray()
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                raw.extend(chunk)
        finally:
            os.close(descriptor)
        if raw and raw[-1:] != b"\n":
            _fail("capacity_ledger_tampered", "capacity ledger has a torn trailing event")
        lines = bytes(raw).splitlines()
        if len(lines) > MAX_EVENTS:
            _fail("capacity_ledger_oversize", "capacity ledger exceeds its event ceiling")
        events: List[Dict[str, Any]] = []
        previous: Optional[str] = None
        for index, line in enumerate(lines, 1):
            if not line or len(line) > MAX_EVENT_BYTES:
                _fail("capacity_ledger_tampered", "capacity ledger event size is invalid")
            try:
                value = json.loads(
                    line.decode("utf-8"),
                    object_pairs_hook=_reject_pairs,
                    parse_constant=_reject_constant,
                )
            except CapacityReservationError:
                raise
            except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
                raise CapacityReservationError(
                    "capacity_ledger_tampered", "capacity ledger contains invalid JSON"
                ) from exc
            if not isinstance(value, dict):
                _fail("capacity_ledger_tampered", "capacity ledger event must be an object")
            if (
                value.get("schema") != LEDGER_SCHEMA
                or value.get("sequence") != index
                or value.get("previous_event_sha256") != previous
                or value.get("event_sha256") != self._event_digest(value)
                or value.get("device") != dict(device)
                or value.get("event_type")
                not in {"admitted", "renewed", "released", "recovered", "denied"}
                or not isinstance(value.get("event_id"), str)
                or not str(value["event_id"]).startswith(
                    "urn:hapa:language:capacity-event:"
                )
                or not isinstance(value.get("reservation_id"), str)
                or _TOKEN_RE.fullmatch(str(value["reservation_id"])) is None
                or not isinstance(value.get("event_sha256"), str)
                or _DIGEST_RE.fullmatch(str(value["event_sha256"])) is None
            ):
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger chain or event identity does not verify",
                )
            common_fields = {
                "schema",
                "sequence",
                "previous_event_sha256",
                "event_id",
                "event_type",
                "event_at",
                "device",
                "reservation_id",
                "event_sha256",
            }
            specific_fields = {
                "admitted": {"receipt"},
                "renewed": {
                    "process_identity",
                    "measured_at",
                    "expires_at",
                    "measurement",
                },
                "released": {"reason"},
                "recovered": {"reason"},
                "denied": {"denial"},
            }
            if set(value) != common_fields | specific_fields[str(value["event_type"])]:
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger event fields are not closed for their event type",
                )
            _parse_timestamp(value.get("event_at"))
            previous = str(value["event_sha256"])
            events.append(value)
        # Validate semantic transitions as well as the byte chain.
        self._project(events, device)
        return events

    def _append_event(
        self,
        path: Path,
        events: List[Dict[str, Any]],
        device: Mapping[str, Any],
        event_type: str,
        reservation_id: str,
        payload: Mapping[str, Any],
    ) -> Dict[str, Any]:
        basis: Dict[str, Any] = {
            "schema": LEDGER_SCHEMA,
            "sequence": len(events) + 1,
            "previous_event_sha256": (
                events[-1]["event_sha256"] if events else None
            ),
            "event_id": "urn:hapa:language:capacity-event:" + str(uuid.uuid4()),
            "event_type": event_type,
            "event_at": _timestamp(self._now()),
            "device": dict(device),
            "reservation_id": reservation_id,
            **dict(payload),
        }
        basis["event_sha256"] = self._event_digest(basis)
        raw = (canonical_json(basis) + "\n").encode("utf-8")
        if len(raw) > MAX_EVENT_BYTES:
            _fail("capacity_event_oversize", "capacity ledger event exceeds its byte ceiling")
        # Never make a syntactically valid but semantically poisoned event
        # durable.  Projection validates the complete candidate transition
        # before append intent or ledger bytes are published.
        self._project([*events, basis], device)
        descriptor = _safe_regular(path, create=True)
        assert descriptor is not None
        prior_bytes = 0
        intent_path: Optional[Path] = None
        intent_identity: Optional[Tuple[int, int]] = None
        try:
            prior_bytes = os.lseek(descriptor, 0, os.SEEK_END)
            prior_raw = self._read_descriptor_bytes(descriptor, MAX_LEDGER_BYTES)
            if len(prior_raw) != prior_bytes:
                _fail(
                    "capacity_ledger_tampered",
                    "capacity ledger length changed before append",
                )
            intent_path, intent_identity = self._write_append_intent(
                path,
                device=device,
                prior_bytes=prior_bytes,
                prior_ledger_sha256=hashlib.sha256(prior_raw).hexdigest(),
                prior_event_sha256=(
                    str(events[-1]["event_sha256"]) if events else None
                ),
                event=basis,
            )
            os.lseek(descriptor, 0, os.SEEK_END)
            try:
                view = memoryview(raw)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        _fail(
                            "capacity_ledger_write_failed",
                            "capacity ledger append stalled",
                        )
                    view = view[written:]
                os.fsync(descriptor)
            except BaseException as original:
                try:
                    # The per-device ledger lock is still held by the caller,
                    # so truncating to the descriptor's exact pre-append size
                    # restores every prior byte without racing another writer.
                    os.ftruncate(descriptor, prior_bytes)
                    os.fsync(descriptor)
                    if os.fstat(descriptor).st_size != prior_bytes:
                        _fail(
                            "capacity_ledger_rollback_failed",
                            "capacity ledger append rollback did not restore its prior length",
                        )
                    assert intent_path is not None and intent_identity is not None
                    self._clear_append_intent(intent_path, intent_identity)
                    intent_path = None
                    intent_identity = None
                except BaseException as rollback:
                    error = CapacityReservationError(
                        "capacity_ledger_rollback_failed",
                        "capacity ledger append requires deterministic intent recovery",
                    )
                    error.original_error_code = getattr(  # type: ignore[attr-defined]
                        original, "code", type(original).__name__
                    )
                    error.rollback_error_code = getattr(  # type: ignore[attr-defined]
                        rollback, "code", type(rollback).__name__
                    )
                    error.cleanup_evidence = {  # type: ignore[attr-defined]
                        "status": "pending_repair",
                        "cleanup_error": getattr(
                            rollback, "code", type(rollback).__name__
                        ),
                        "append_intent_present": bool(
                            intent_path is not None
                            and (
                                intent_path.exists()
                                or intent_path.is_symlink()
                            )
                        ),
                    }
                    raise error from original
                if isinstance(original, OSError):
                    raise CapacityReservationError(
                        "capacity_ledger_write_failed",
                        "capacity ledger append failed before durable commit",
                    ) from original
                raise
            assert intent_path is not None and intent_identity is not None
            try:
                self._clear_append_intent(intent_path, intent_identity)
            except BaseException as cleanup:
                error = CapacityReservationError(
                    "capacity_ledger_recovery_required",
                    "capacity ledger event committed but append intent cleanup remains",
                )
                error.original_error_code = "event_durably_appended"  # type: ignore[attr-defined]
                error.cleanup_evidence = {  # type: ignore[attr-defined]
                    "status": "pending_repair",
                    "cleanup_error": getattr(
                        cleanup, "code", type(cleanup).__name__
                    ),
                    "append_intent_present": True,
                }
                raise error from cleanup
        finally:
            os.close(descriptor)
        events.append(basis)
        return basis

    @staticmethod
    def _validate_receipt(receipt: Any, device: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(receipt, Mapping):
            _fail("capacity_ledger_tampered", "admission receipt is absent")
        value = dict(receipt)
        required = {
            "schema",
            "reservation_id",
            "operation_id",
            "operation_type",
            "idempotency_key",
            "build_peak_bytes",
            "untouched_reserve_bytes",
            "device",
            "process_identity",
            "lease_seconds",
            "volume_total_bytes",
            "immediately_free_bytes",
            "important_usage_available_bytes",
            "estimated_reclaimable_bytes",
            "important_usage_measurement",
            "active_reserved_peak_bytes_before",
            "active_reserved_peak_bytes_after",
            "effective_untouched_reserve_bytes",
            "reserve_guard_bytes",
            "available_for_admission_bytes",
            "measured_at",
            "expires_at",
            "capacity_basis",
            "ok",
            "result",
            "receipt_sha256",
        }
        if set(value) != required or value.get("schema") != RECEIPT_SCHEMA:
            _fail("capacity_ledger_tampered", "admission receipt fields are invalid")
        if value.get("device") != dict(device):
            _fail("capacity_ledger_tampered", "admission receipt device drifted")
        if (
            set(device) != {"filesystem_device", "device_key"}
            or isinstance(device.get("filesystem_device"), bool)
            or not isinstance(device.get("filesystem_device"), int)
            or device["filesystem_device"] < 0
            or not isinstance(device.get("device_key"), str)
            or _DIGEST_RE.fullmatch(str(device["device_key"])) is None
        ):
            _fail("capacity_ledger_tampered", "admission receipt device is invalid")
        if value.get("receipt_sha256") != _sha256_json(
            {key: item for key, item in value.items() if key != "receipt_sha256"}
        ):
            _fail("capacity_ledger_tampered", "admission receipt digest is invalid")
        if value.get("ok") is not True or value.get("result") != "capacity_reserved":
            _fail("capacity_ledger_tampered", "ledger contains a non-admitted receipt")
        for field in (
            "build_peak_bytes",
            "untouched_reserve_bytes",
            "lease_seconds",
            "volume_total_bytes",
            "immediately_free_bytes",
            "active_reserved_peak_bytes_before",
            "active_reserved_peak_bytes_after",
            "effective_untouched_reserve_bytes",
            "reserve_guard_bytes",
            "available_for_admission_bytes",
        ):
            if isinstance(value.get(field), bool) or not isinstance(value.get(field), int) or value[field] < 0:
                _fail("capacity_ledger_tampered", "admission receipt numeric field is invalid")
        important = value.get("important_usage_available_bytes")
        reclaimable = value.get("estimated_reclaimable_bytes")
        for field, optional_value in (
            ("important_usage_available_bytes", important),
            ("estimated_reclaimable_bytes", reclaimable),
        ):
            if optional_value is not None and (
                isinstance(optional_value, bool)
                or not isinstance(optional_value, int)
                or optional_value < 0
            ):
                _fail(
                    "capacity_ledger_tampered",
                    "admission %s is invalid" % field,
                )
        if important is not None and (
            important < value["immediately_free_bytes"]
        ):
            _fail(
                "capacity_ledger_tampered",
                "admission important-use capacity is invalid",
            )
        expected_reclaimable = (
            None
            if important is None
            else max(0, important - value["immediately_free_bytes"])
        )
        if reclaimable != expected_reclaimable:
            _fail(
                "capacity_ledger_tampered",
                "admission reclaimable capacity arithmetic is invalid",
            )
        if not isinstance(value.get("important_usage_measurement"), Mapping):
            _fail(
                "capacity_ledger_tampered",
                "admission important-use measurement is invalid",
            )
        if value["active_reserved_peak_bytes_after"] != (
            value["active_reserved_peak_bytes_before"] + value["build_peak_bytes"]
        ):
            _fail("capacity_ledger_tampered", "admission aggregate arithmetic is invalid")
        if value["reserve_guard_bytes"] != _reserve_guard(
            value["effective_untouched_reserve_bytes"]
        ):
            _fail("capacity_ledger_tampered", "admission reserve guard is invalid")
        measured = _parse_timestamp(value.get("measured_at"))
        expires = _parse_timestamp(value.get("expires_at"))
        if expires <= measured:
            _fail("capacity_ledger_tampered", "admission lease window is invalid")
        identity = value.get("process_identity")
        if (
            not isinstance(identity, Mapping)
            or set(identity) != {"pid", "process_start_marker", "boot_marker"}
            or isinstance(identity.get("pid"), bool)
            or not isinstance(identity.get("pid"), int)
            or identity["pid"] <= 0
            or not isinstance(identity.get("process_start_marker"), str)
            or not identity["process_start_marker"]
            or not isinstance(identity.get("boot_marker"), str)
            or not identity["boot_marker"]
        ):
            _fail("capacity_ledger_tampered", "admission process identity is invalid")
        for field in ("operation_id", "operation_type", "idempotency_key", "reservation_id"):
            if not isinstance(value.get(field), str) or _TOKEN_RE.fullmatch(value[field]) is None:
                _fail("capacity_ledger_tampered", "admission token is invalid")
        return value

    def _project(
        self, events: List[Dict[str, Any]], device: Mapping[str, Any]
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        all_receipts: Dict[str, Dict[str, Any]] = {}
        active: Dict[str, Dict[str, Any]] = {}
        idempotency: Dict[str, str] = {}
        for event in events:
            event_type = event["event_type"]
            reservation_id = event["reservation_id"]
            if event_type == "denied":
                denial = event.get("denial")
                expected_denial_fields = {
                    "operation_id",
                    "operation_type",
                    "idempotency_key",
                    "build_peak_bytes",
                    "untouched_reserve_bytes",
                    "process_identity",
                    "measurement",
                    "active_reserved_peak_bytes",
                    "effective_untouched_reserve_bytes",
                    "reserve_guard_bytes",
                    "required_capacity_bytes",
                    "available_for_admission_bytes",
                    "reason",
                    "queue_state",
                }
                if (
                    not isinstance(denial, Mapping)
                    or set(denial) != expected_denial_fields
                    or denial.get("reason") != "aggregate_capacity_unavailable"
                    or denial.get("queue_state")
                    != "not_queued_explicit_retry_required"
                ):
                    _fail("capacity_ledger_tampered", "capacity denial event is invalid")
                for field in ("operation_id", "operation_type", "idempotency_key"):
                    if (
                        not isinstance(denial.get(field), str)
                        or _TOKEN_RE.fullmatch(str(denial[field])) is None
                    ):
                        _fail("capacity_ledger_tampered", "capacity denial token is invalid")
                for field in (
                    "build_peak_bytes",
                    "untouched_reserve_bytes",
                    "active_reserved_peak_bytes",
                    "effective_untouched_reserve_bytes",
                    "reserve_guard_bytes",
                    "required_capacity_bytes",
                    "available_for_admission_bytes",
                ):
                    if (
                        isinstance(denial.get(field), bool)
                        or not isinstance(denial.get(field), int)
                        or denial[field] < 0
                    ):
                        _fail("capacity_ledger_tampered", "capacity denial arithmetic is invalid")
                measurement = denial.get("measurement")
                if (
                    denial["required_capacity_bytes"]
                    != denial["active_reserved_peak_bytes"]
                    + denial["build_peak_bytes"]
                    + denial["effective_untouched_reserve_bytes"]
                    + denial["reserve_guard_bytes"]
                    or denial["reserve_guard_bytes"]
                    != _reserve_guard(denial["effective_untouched_reserve_bytes"])
                    or not isinstance(denial.get("process_identity"), Mapping)
                    or set(denial["process_identity"])
                    != {"pid", "process_start_marker", "boot_marker"}
                    or not isinstance(measurement, Mapping)
                ):
                    _fail("capacity_ledger_tampered", "capacity denial binding is invalid")
                self._validate_projected_measurement(
                    measurement, label="capacity denial"
                )
                expected_available = max(
                    int(measurement["immediately_free_bytes"]),
                    int(measurement["important_usage_available_bytes"] or 0),
                )
                if denial["available_for_admission_bytes"] != expected_available:
                    _fail(
                        "capacity_ledger_tampered",
                        "capacity denial available capacity is invalid",
                    )
                continue
            if event_type == "admitted":
                receipt = self._validate_receipt(event.get("receipt"), device)
                if (
                    receipt["reservation_id"] != reservation_id
                    or reservation_id in all_receipts
                    or receipt["idempotency_key"] in idempotency
                ):
                    _fail("capacity_ledger_tampered", "admission identity is duplicated")
                all_receipts[reservation_id] = receipt
                active[reservation_id] = dict(receipt)
                idempotency[receipt["idempotency_key"]] = reservation_id
                continue
            if reservation_id not in all_receipts:
                _fail("capacity_ledger_tampered", "ledger transition references no admission")
            if event_type == "renewed":
                if reservation_id not in active:
                    _fail("capacity_ledger_tampered", "closed reservation was renewed")
                identity = event.get("process_identity")
                if identity != active[reservation_id]["process_identity"]:
                    _fail("capacity_ledger_tampered", "renewal process identity drifted")
                measured = _parse_timestamp(event.get("measured_at"))
                expires = _parse_timestamp(event.get("expires_at"))
                if expires <= measured:
                    _fail("capacity_ledger_tampered", "renewal lease window is invalid")
                measurement = event.get("measurement")
                if not isinstance(measurement, Mapping):
                    _fail("capacity_ledger_tampered", "renewal measurement is invalid")
                self._validate_projected_measurement(
                    measurement, label="renewal"
                )
                active[reservation_id]["measured_at"] = event["measured_at"]
                active[reservation_id]["expires_at"] = event["expires_at"]
                for key in (
                    "volume_total_bytes",
                    "immediately_free_bytes",
                    "important_usage_available_bytes",
                    "estimated_reclaimable_bytes",
                    "important_usage_measurement",
                    "capacity_basis",
                ):
                    if key in measurement:
                        active[reservation_id][key] = measurement[key]
                continue
            if reservation_id not in active:
                _fail("capacity_ledger_tampered", "reservation was closed more than once")
            reason = event.get("reason")
            allowed_reasons = (
                {"operation_finished", "capacity_guard_failed", "heartbeat_failed"}
                if event_type == "released"
                else {"lease_expired", "reboot_detected", "process_exited", "pid_reused"}
            )
            if reason not in allowed_reasons:
                _fail("capacity_ledger_tampered", "closure reason is invalid")
            del active[reservation_id]
        return all_receipts, active

    @staticmethod
    def _validate_projected_measurement(
        measurement: Mapping[str, Any], *, label: str
    ) -> None:
        """Validate the closed capacity observation carried by ledger events."""

        expected = {
            "volume_total_bytes",
            "immediately_free_bytes",
            "important_usage_available_bytes",
            "estimated_reclaimable_bytes",
            "important_usage_measurement",
            "capacity_basis",
        }
        if set(measurement) != expected:
            _fail(
                "capacity_ledger_tampered",
                "%s measurement fields are invalid" % label,
            )
        for field in ("volume_total_bytes", "immediately_free_bytes"):
            if (
                isinstance(measurement.get(field), bool)
                or not isinstance(measurement.get(field), int)
                or measurement[field] < 0
            ):
                _fail(
                    "capacity_ledger_tampered",
                    "%s measurement is invalid" % label,
                )
        important = measurement.get("important_usage_available_bytes")
        reclaimable = measurement.get("estimated_reclaimable_bytes")
        for value in (important, reclaimable):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                _fail(
                    "capacity_ledger_tampered",
                    "%s optional capacity is invalid" % label,
                )
        if important is not None and important < measurement["immediately_free_bytes"]:
            _fail(
                "capacity_ledger_tampered",
                "%s important-use capacity is invalid" % label,
            )
        expected_reclaimable = (
            None
            if important is None
            else important - measurement["immediately_free_bytes"]
        )
        if reclaimable != expected_reclaimable:
            _fail(
                "capacity_ledger_tampered",
                "%s reclaimable capacity arithmetic is invalid" % label,
            )
        expected_basis = (
            "macos_important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        )
        if (
            measurement.get("capacity_basis") != expected_basis
            or not isinstance(measurement.get("important_usage_measurement"), Mapping)
        ):
            _fail(
                "capacity_ledger_tampered",
                "%s capacity basis is invalid" % label,
            )

    def _liveness_reason(
        self, receipt: Mapping[str, Any], *, now: datetime
    ) -> Optional[str]:
        if _parse_timestamp(receipt.get("expires_at")) <= now:
            return "lease_expired"
        identity = receipt["process_identity"]
        if identity["boot_marker"] != self._boot_marker_provider():
            return "reboot_detected"
        marker = self._process_marker_provider(int(identity["pid"]))
        if marker is None:
            return "process_exited"
        if marker != identity["process_start_marker"]:
            return "pid_reused"
        return None

    def _recover_locked(
        self,
        path: Path,
        events: List[Dict[str, Any]],
        device: Mapping[str, Any],
        *,
        exclude: Optional[str] = None,
    ) -> int:
        _all, active = self._project(events, device)
        now = self._now().astimezone(timezone.utc)
        recovered = 0
        for reservation_id, receipt in sorted(active.items()):
            if reservation_id == exclude:
                continue
            reason = self._liveness_reason(receipt, now=now)
            if reason is None:
                continue
            self._append_event(
                path,
                events,
                device,
                "recovered",
                reservation_id,
                {"reason": reason},
            )
            recovered += 1
        return recovered

    def _measurement(self, anchor: Path) -> Dict[str, Any]:
        raw = dict(self._capacity_probe(anchor))
        required = {
            "volume_total_bytes",
            "immediately_free_bytes",
            "important_usage_available_bytes",
            "estimated_reclaimable_bytes",
            "important_usage_measurement",
        }
        if set(raw) != required:
            _fail("capacity_measurement_invalid", "capacity provider fields are invalid")
        for field in ("volume_total_bytes", "immediately_free_bytes"):
            if isinstance(raw.get(field), bool) or not isinstance(raw.get(field), int) or raw[field] < 0:
                _fail("capacity_measurement_invalid", "capacity measurement is invalid")
        for field in ("important_usage_available_bytes", "estimated_reclaimable_bytes"):
            if raw.get(field) is not None and (
                isinstance(raw[field], bool)
                or not isinstance(raw[field], int)
                or raw[field] < 0
            ):
                _fail("capacity_measurement_invalid", "capacity measurement is invalid")
        if not isinstance(raw.get("important_usage_measurement"), Mapping):
            _fail(
                "capacity_measurement_invalid",
                "important-use measurement evidence must be an object",
            )
        important = raw["important_usage_available_bytes"]
        if important is not None and important < raw["immediately_free_bytes"]:
            _fail("capacity_measurement_invalid", "important-usage capacity is inconsistent")
        expected_reclaimable = (
            None
            if important is None
            else max(0, important - raw["immediately_free_bytes"])
        )
        if raw["estimated_reclaimable_bytes"] != expected_reclaimable:
            _fail(
                "capacity_measurement_invalid",
                "estimated reclaimable capacity does not match important-use minus immediate capacity",
            )
        raw["capacity_basis"] = (
            "macos_important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        )
        raw["important_usage_measurement"] = dict(
            raw["important_usage_measurement"]
        )
        return raw

    def acquire(
        self,
        *,
        target_path: Union[str, Path],
        operation_id: str,
        operation_type: str,
        build_peak_bytes: int,
        untouched_reserve_bytes: int,
        idempotency_key: str,
    ) -> "CapacityReservation":
        operation_id = _token(operation_id, "operation_id")
        operation_type = _token(operation_type, "operation_type")
        idempotency_key = _token(idempotency_key, "idempotency_key")
        peak = _nonnegative(build_peak_bytes, "build_peak_bytes")
        reserve = _nonnegative(untouched_reserve_bytes, "untouched_reserve_bytes")
        identity = self.process_identity
        with self._locked(target_path, create=True) as (anchor, device, ledger_path):
            assert ledger_path is not None
            events = self._read_events(ledger_path, device)
            self._recover_locked(ledger_path, events, device)
            all_receipts, active = self._project(events, device)
            existing = next(
                (
                    receipt
                    for receipt in all_receipts.values()
                    if receipt["idempotency_key"] == idempotency_key
                ),
                None,
            )
            requested = {
                "operation_id": operation_id,
                "operation_type": operation_type,
                "build_peak_bytes": peak,
                "untouched_reserve_bytes": reserve,
                "device": dict(device),
                "process_identity": identity,
            }
            if existing is not None:
                matches = all(existing.get(key) == value for key, value in requested.items())
                if not matches:
                    _fail(
                        "capacity_idempotency_conflict",
                        "idempotency key is bound to a different reservation request",
                    )
                if existing["reservation_id"] not in active:
                    _fail(
                        "capacity_idempotency_closed",
                        "idempotent reservation request is already closed",
                    )
                return CapacityReservation(self, target_path, active[existing["reservation_id"]])
            measurement = self._measurement(anchor)
            active_peak = sum(int(item["build_peak_bytes"]) for item in active.values())
            effective_reserve = max(
                [reserve]
                + [int(item["untouched_reserve_bytes"]) for item in active.values()]
            )
            reserve_guard = _reserve_guard(effective_reserve)
            available = max(
                int(measurement["immediately_free_bytes"]),
                int(measurement["important_usage_available_bytes"] or 0),
            )
            after = active_peak + peak
            if (
                int(measurement["immediately_free_bytes"])
                < effective_reserve + reserve_guard
                or after + effective_reserve + reserve_guard > available
            ):
                denial_id = "capacity-denial:" + uuid.uuid4().hex
                self._append_event(
                    ledger_path,
                    events,
                    device,
                    "denied",
                    denial_id,
                    {
                        "denial": {
                            "operation_id": operation_id,
                            "operation_type": operation_type,
                            "idempotency_key": idempotency_key,
                            "build_peak_bytes": peak,
                            "untouched_reserve_bytes": reserve,
                            "process_identity": identity,
                            "measurement": measurement,
                            "active_reserved_peak_bytes": active_peak,
                            "effective_untouched_reserve_bytes": effective_reserve,
                            "reserve_guard_bytes": reserve_guard,
                            "required_capacity_bytes": (
                                after + effective_reserve + reserve_guard
                            ),
                            "available_for_admission_bytes": available,
                            "reason": "aggregate_capacity_unavailable",
                            "queue_state": "not_queued_explicit_retry_required",
                        }
                    },
                )
                _fail(
                    "capacity_reservation_denied",
                    "aggregate device reservations would overcommit capacity or cross the untouched reserve",
                )
            measured = self._now().astimezone(timezone.utc)
            reservation_id = "capacity-reservation:" + uuid.uuid4().hex
            receipt: Dict[str, Any] = {
                "schema": RECEIPT_SCHEMA,
                "reservation_id": reservation_id,
                "operation_id": operation_id,
                "operation_type": operation_type,
                "idempotency_key": idempotency_key,
                "build_peak_bytes": peak,
                "untouched_reserve_bytes": reserve,
                "device": dict(device),
                "process_identity": identity,
                "lease_seconds": self.lease_seconds,
                "volume_total_bytes": measurement["volume_total_bytes"],
                "immediately_free_bytes": measurement["immediately_free_bytes"],
                "important_usage_available_bytes": measurement[
                    "important_usage_available_bytes"
                ],
                "estimated_reclaimable_bytes": measurement[
                    "estimated_reclaimable_bytes"
                ],
                "important_usage_measurement": measurement[
                    "important_usage_measurement"
                ],
                "active_reserved_peak_bytes_before": active_peak,
                "active_reserved_peak_bytes_after": after,
                "effective_untouched_reserve_bytes": effective_reserve,
                "reserve_guard_bytes": reserve_guard,
                "available_for_admission_bytes": available,
                "measured_at": _timestamp(measured),
                "expires_at": _timestamp(
                    measured + timedelta(seconds=self.lease_seconds)
                ),
                "capacity_basis": measurement["capacity_basis"],
                "ok": True,
                "result": "capacity_reserved",
            }
            receipt["receipt_sha256"] = _sha256_json(receipt)
            self._append_event(
                ledger_path,
                events,
                device,
                "admitted",
                reservation_id,
                {"receipt": receipt},
            )
            return CapacityReservation(self, target_path, receipt)

    def renew(
        self, target_path: Union[str, Path], reservation_id: str
    ) -> Dict[str, Any]:
        identity = self.process_identity
        with self._locked(target_path, create=False) as (anchor, device, ledger_path):
            if ledger_path is None:
                _fail("capacity_reservation_missing", "reservation ledger is absent")
            events = self._read_events(ledger_path, device)
            self._recover_locked(
                ledger_path, events, device, exclude=reservation_id
            )
            _all, active = self._project(events, device)
            receipt = active.get(reservation_id)
            if receipt is None:
                _fail("capacity_reservation_expired", "reservation is no longer active")
            if receipt["process_identity"] != identity:
                _fail(
                    "capacity_reservation_owner_mismatch",
                    "reservation belongs to a different process identity",
                )
            now = self._now().astimezone(timezone.utc)
            reason = self._liveness_reason(receipt, now=now)
            if reason is not None:
                self._append_event(
                    ledger_path,
                    events,
                    device,
                    "recovered",
                    reservation_id,
                    {"reason": reason},
                )
                _fail("capacity_reservation_expired", "reservation is no longer active")
            measurement = self._measurement(anchor)
            effective_reserve = max(
                int(item["untouched_reserve_bytes"]) for item in active.values()
            )
            reserve_guard = _reserve_guard(effective_reserve)
            if (
                int(measurement["immediately_free_bytes"])
                < effective_reserve + reserve_guard
            ):
                _fail(
                    "capacity_reserve_breached",
                    "renewal reached the pre-reserve safety guard",
                )
            expires = now + timedelta(seconds=int(receipt["lease_seconds"]))
            payload = {
                "process_identity": identity,
                "measured_at": _timestamp(now),
                "expires_at": _timestamp(expires),
                "measurement": measurement,
            }
            self._append_event(
                ledger_path,
                events,
                device,
                "renewed",
                reservation_id,
                payload,
            )
            _all, active = self._project(events, device)
            return active[reservation_id]

    def runtime_capacity(
        self, target_path: Union[str, Path], receipt: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Remeasure the hard reserve without appending a renewal event."""

        anchor = _target_anchor(target_path)
        device = self._device(anchor)
        if receipt.get("device") != device:
            _fail(
                "capacity_reservation_device_mismatch",
                "reservation target device changed",
            )
        reserve = int(receipt.get("effective_untouched_reserve_bytes", -1))
        guard = int(receipt.get("reserve_guard_bytes", -1))
        if reserve < 0 or guard != _reserve_guard(reserve):
            _fail(
                "capacity_reservation_invalid",
                "reservation reserve binding is invalid",
            )
        measurement = self._measurement(anchor)
        if int(measurement["immediately_free_bytes"]) < reserve + guard:
            _fail(
                "capacity_reserve_breached",
                "operation reached the pre-reserve safety guard",
            )
        return measurement

    def release(
        self,
        target_path: Union[str, Path],
        reservation_id: str,
        *,
        reason: str = "operation_finished",
    ) -> Dict[str, Any]:
        if reason not in {
            "operation_finished",
            "capacity_guard_failed",
            "heartbeat_failed",
        }:
            _fail("capacity_request_invalid", "reservation release reason is invalid")
        identity = self.process_identity
        with self._locked(target_path, create=False) as (_anchor, device, ledger_path):
            if ledger_path is None:
                _fail("capacity_reservation_missing", "reservation ledger is absent")
            events = self._read_events(ledger_path, device)
            all_receipts, active = self._project(events, device)
            receipt = all_receipts.get(reservation_id)
            if receipt is None:
                _fail("capacity_reservation_missing", "reservation does not exist")
            if reservation_id not in active:
                return {
                    "ok": True,
                    "reservation_id": reservation_id,
                    "status": "already_closed",
                }
            if receipt["process_identity"] != identity:
                _fail(
                    "capacity_reservation_owner_mismatch",
                    "reservation belongs to a different process identity",
                )
            liveness_reason = self._liveness_reason(
                receipt, now=self._now().astimezone(timezone.utc)
            )
            if liveness_reason is not None:
                self._append_event(
                    ledger_path,
                    events,
                    device,
                    "recovered",
                    reservation_id,
                    {"reason": liveness_reason},
                )
                _fail(
                    "capacity_reservation_expired",
                    "reservation is no longer active",
                )
            event = self._append_event(
                ledger_path,
                events,
                device,
                "released",
                reservation_id,
                {"reason": reason},
            )
            return {
                "ok": True,
                "reservation_id": reservation_id,
                "status": "released",
                "event_sha256": event["event_sha256"],
            }

    def recover(self, target_path: Union[str, Path]) -> Dict[str, Any]:
        with self._locked(target_path, create=False) as (_anchor, device, ledger_path):
            if ledger_path is None:
                return {"ok": True, "recovered": 0}
            events = self._read_events(ledger_path, device)
            recovered = self._recover_locked(ledger_path, events, device)
            return {"ok": True, "recovered": recovered}

    def assert_active(
        self, target_path: Union[str, Path], reservation_id: str
    ) -> Dict[str, Any]:
        with self._locked(target_path, create=False) as (_anchor, device, ledger_path):
            if ledger_path is None:
                _fail("capacity_reservation_missing", "reservation ledger is absent")
            events = self._read_events(ledger_path, device)
            _all, active = self._project(events, device)
            receipt = active.get(reservation_id)
            if receipt is None:
                _fail("capacity_reservation_expired", "reservation is no longer active")
            reason = self._liveness_reason(
                receipt, now=self._now().astimezone(timezone.utc)
            )
            if reason is not None:
                _fail("capacity_reservation_expired", "reservation is no longer active")
            if receipt["process_identity"] != self.process_identity:
                _fail(
                    "capacity_reservation_owner_mismatch",
                    "reservation belongs to a different process identity",
                )
            return receipt

    def status(self, target_path: Union[str, Path]) -> Dict[str, Any]:
        """Return a read-only, path- and process-redacted device projection."""

        with self._locked(target_path, create=False) as (_anchor, device, ledger_path):
            events = self._read_events(ledger_path, device)
            _all, active = self._project(events, device)
            now = self._now().astimezone(timezone.utc)
            rows = []
            recoverable = 0
            for receipt in sorted(
                active.values(), key=lambda item: (item["operation_type"], item["reservation_id"])
            ):
                reason = self._liveness_reason(receipt, now=now)
                recoverable += int(reason is not None)
                rows.append(
                    {
                        "reservation_sha256": hashlib.sha256(
                            receipt["reservation_id"].encode("utf-8")
                        ).hexdigest(),
                        "operation_sha256": hashlib.sha256(
                            receipt["operation_id"].encode("utf-8")
                        ).hexdigest(),
                        "operation_type": receipt["operation_type"],
                        "build_peak_bytes": receipt["build_peak_bytes"],
                        "untouched_reserve_bytes": receipt[
                            "untouched_reserve_bytes"
                        ],
                        "reserve_guard_bytes": receipt["reserve_guard_bytes"],
                        "measured_at": receipt["measured_at"],
                        "expires_at": receipt["expires_at"],
                        "recoverable": reason is not None,
                        "recovery_reason": reason,
                    }
                )
            latest = active.values()
            aggregate = sum(int(item["build_peak_bytes"]) for item in latest)
            denials = [
                item["denial"]
                for item in events
                if item["event_type"] == "denied"
            ][-10:]
            redacted_denials = [
                {
                    "operation_sha256": hashlib.sha256(
                        item["operation_id"].encode("utf-8")
                    ).hexdigest(),
                    "operation_type": item["operation_type"],
                    "build_peak_bytes": item["build_peak_bytes"],
                    "untouched_reserve_bytes": item["untouched_reserve_bytes"],
                    "required_capacity_bytes": item["required_capacity_bytes"],
                    "available_for_admission_bytes": item[
                        "available_for_admission_bytes"
                    ],
                    "reason": item["reason"],
                    "queue_state": item["queue_state"],
                }
                for item in denials
            ]
            return {
                "ok": True,
                "schema": STATUS_SCHEMA,
                "device_sha256": str(device["device_key"]),
                "filesystem_device_redacted": True,
                "ledger_present": ledger_path is not None and ledger_path.exists(),
                "ledger_event_count": len(events),
                "ledger_tip_sha256": events[-1]["event_sha256"] if events else None,
                "active_reservation_count": len(active),
                "live_reservation_count": len(active) - recoverable,
                "recoverable_reservation_count": recoverable,
                "queued_reservation_count": 0,
                "queue_policy": "fail_closed_no_implicit_queue_explicit_retry_required",
                "aggregate_reserved_peak_bytes": aggregate,
                "paths_redacted": True,
                "process_identities_redacted": True,
                "idempotency_keys_redacted": True,
                "active": rows,
                "recent_denials": redacted_denials,
            }


class CapacityReservation:
    """Renewable process-bound handle returned by one atomic admission."""

    def __init__(
        self,
        coordinator: CapacityReservationCoordinator,
        target_path: Union[str, Path],
        receipt: Mapping[str, Any],
    ) -> None:
        self.coordinator = coordinator
        self.target_path = Path(target_path)
        self.receipt = dict(receipt)
        self.reservation_id = str(receipt["reservation_id"])
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error: Optional[BaseException] = None
        self._closed = False
        self._release_attempted = False
        self._last_assertion = 0.0
        self._last_capacity_check = 0.0

    def start_auto_renew(self) -> "CapacityReservation":
        if self._closed:
            _fail("capacity_reservation_closed", "reservation is already closed")
        if self._thread is not None:
            return self
        # Five-second remeasurement bounds reserve-crossing detection during
        # fast SQLite allocation. Lease events remain at most every thirty
        # seconds so a day-long build does not create quadratic ledger I/O.
        interval = max(1.0, min(5.0, float(self.receipt["lease_seconds"]) / 3.0))
        renew_interval = max(
            interval, min(30.0, float(self.receipt["lease_seconds"]) / 3.0)
        )

        def heartbeat() -> None:
            last_renewed = time.monotonic()
            while not self._stop.wait(interval):
                try:
                    self.coordinator.runtime_capacity(
                        self.target_path, self.receipt
                    )
                    current = time.monotonic()
                    if current - last_renewed >= renew_interval:
                        self.receipt = self.coordinator.renew(
                            self.target_path, self.reservation_id
                        )
                        last_renewed = current
                except BaseException as exc:
                    self._error = exc
                    self._stop.set()
                    return

        self._thread = threading.Thread(
            target=heartbeat,
            name="hapa-capacity-reservation-heartbeat",
            daemon=True,
        )
        self._thread.start()
        return self

    def renew(self) -> Dict[str, Any]:
        self.check(force=False)
        self.receipt = self.coordinator.renew(self.target_path, self.reservation_id)
        return dict(self.receipt)

    def check(self, *, force: bool = False) -> Dict[str, Any]:
        if self._error is not None:
            if isinstance(self._error, CapacityReservationError):
                raise self._error
            raise CapacityReservationError(
                "capacity_reservation_heartbeat_failed",
                "capacity reservation heartbeat failed",
            ) from self._error
        if self._closed:
            _fail("capacity_reservation_closed", "reservation is already closed")
        current = time.monotonic()
        if force or current - self._last_capacity_check >= 1.0:
            self.coordinator.runtime_capacity(self.target_path, self.receipt)
            self._last_capacity_check = current
        if force or current - self._last_assertion >= 5.0:
            self.receipt = self.coordinator.assert_active(
                self.target_path, self.reservation_id
            )
            self._last_assertion = current
        return dict(self.receipt)

    def close(self) -> Dict[str, Any]:
        if self._closed:
            return {
                "ok": True,
                "reservation_id": self.reservation_id,
                "status": "already_closed",
            }
        self._stop.set()
        if self._thread is not None:
            # Never append a release while the heartbeat can still renew or
            # report a reserve breach.  A bounded wait keeps close retryable
            # when a provider is wedged: the reservation remains active and
            # ``_closed`` remains false, so a later close can finish against
            # the same ledger truth.
            deadline = time.monotonic() + max(
                5.0, min(30.0, float(self.receipt["lease_seconds"]))
            )
            while self._thread.is_alive() and time.monotonic() < deadline:
                self._thread.join(timeout=0.25)
            if self._thread.is_alive():
                _fail(
                    "capacity_reservation_heartbeat_join_timeout",
                    "capacity heartbeat did not stop; reservation was not released",
                )
        heartbeat_error = self._error
        if heartbeat_error is None and not self._release_attempted:
            try:
                self.check(force=True)
            except BaseException as exc:
                heartbeat_error = exc
        release_reason = "operation_finished"
        if heartbeat_error is not None:
            release_reason = (
                "capacity_guard_failed"
                if isinstance(heartbeat_error, CapacityReservationError)
                and heartbeat_error.code == "capacity_reserve_breached"
                else "heartbeat_failed"
            )
        result: Optional[Dict[str, Any]] = None
        release_error: Optional[BaseException] = None
        self._release_attempted = True
        try:
            result = self.coordinator.release(
                self.target_path,
                self.reservation_id,
                reason=release_reason,
            )
        except BaseException as exc:
            release_error = exc
        # A failed append is not a close.  Leave the handle retryable so the
        # next call re-reads ledger truth and either appends the release or
        # observes an already-durable release from a torn caller response.
        if release_error is None or (
            heartbeat_error is not None
            and isinstance(release_error, CapacityReservationError)
            and release_error.code == "capacity_reservation_expired"
        ):
            self._closed = True
        # A ledger/ownership failure while closing is stronger evidence than
        # the earlier heartbeat symptom and must never be hidden by it.  The
        # one expected exception is expiry recovery: in that case the
        # heartbeat failure remains the caller-facing cause while the ledger
        # truthfully records the recovered close.
        if release_error is not None and not (
            heartbeat_error is not None
            and isinstance(release_error, CapacityReservationError)
            and release_error.code == "capacity_reservation_expired"
        ):
            raise release_error
        if heartbeat_error is not None:
            if isinstance(heartbeat_error, CapacityReservationError):
                raise heartbeat_error
            raise CapacityReservationError(
                "capacity_reservation_heartbeat_failed",
                "capacity reservation heartbeat failed",
            ) from heartbeat_error
        if release_error is not None:
            raise release_error
        assert result is not None
        return result

    def __enter__(self) -> "CapacityReservation":
        return self.start_auto_renew()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        try:
            self.close()
        except Exception as cleanup:
            if exc is None:
                raise
            original_code = getattr(exc, "code", type(exc).__name__)
            cleanup_code = getattr(cleanup, "code", type(cleanup).__name__)
            combined = CapacityReservationError(
                "capacity_reservation_close_failed_after_operation",
                "operation_error=%s; close_error=%s"
                % (original_code, cleanup_code),
            )
            combined.original_error_code = str(original_code)  # type: ignore[attr-defined]
            combined.cleanup_evidence = {  # type: ignore[attr-defined]
                "status": "failed",
                "cleanup_error": str(cleanup_code),
            }
            raise combined from exc
        return False


def validate_reservation_receipt_binding(
    receipt: Mapping[str, Any],
) -> Dict[str, Any]:
    """Validate the complete cryptographic admission-receipt binding.

    Artifact verifiers use this closed projection instead of trusting an
    unattached 64-hex claim.  Ledger presence is deliberately a separate live
    coordination concern; this proves that every admission field carried by
    an immutable artifact is exactly the field set covered by its digest.
    """

    if not isinstance(receipt, Mapping):
        _fail("capacity_receipt_invalid", "capacity receipt binding is absent")
    device = receipt.get("device")
    if not isinstance(device, Mapping):
        _fail("capacity_receipt_invalid", "capacity receipt device binding is absent")
    try:
        return CapacityReservationCoordinator._validate_receipt(receipt, device)
    except CapacityReservationError as exc:
        raise CapacityReservationError(
            "capacity_receipt_invalid",
            "capacity receipt cryptographic binding does not verify",
        ) from exc


def reserve_capacity(
    registry_root: Optional[Union[str, Path]] = None,
    *,
    target_path: Union[str, Path],
    operation_id: str,
    operation_type: str,
    build_peak_bytes: int,
    untouched_reserve_bytes: int,
    idempotency_key: Optional[str] = None,
) -> CapacityReservation:
    """Generic safe hook for acquisition and extraction implementations."""

    key = idempotency_key or (operation_type + ":" + uuid.uuid4().hex)
    return CapacityReservationCoordinator(
        capacity_control_root(registry_root), create_registry=True
    ).acquire(
        target_path=target_path,
        operation_id=operation_id,
        operation_type=operation_type,
        build_peak_bytes=build_peak_bytes,
        untouched_reserve_bytes=untouched_reserve_bytes,
        idempotency_key=key,
    )
