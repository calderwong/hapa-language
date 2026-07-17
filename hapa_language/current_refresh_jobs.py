"""Durable operator jobs for the locked WikiDict current refresh.

The pure projection in :mod:`hapa_language.current_refresh_projection` remains
read-only.  This module is the separate mutation boundary: commands are closed,
events are immutable files in one hash chain, work is leased outside HTTP
requests, and every public result is a redacted projection of that ledger.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .events import canonical_json
from .mutation_lock import (
    CrossProcessMutationLock,
    MutationLockError,
    MutationLockTimeout,
)
from .wikidict_current_refresh import (
    LANGUAGES,
    SNAPSHOT_DATE,
    TABLES,
    CurrentDumpAcquirer,
    CurrentRefreshBuilder,
    CurrentRefreshError,
    CurrentSnapshotQuery,
    capacity_preflight,
    capacity_receipt_is_live,
    locked_manifest,
)


EVENT_SCHEMA = "hapa.language.current-refresh-job-event.v1"
JOB_SCHEMA = "hapa.language.current-refresh-job.v1"
JOB_LIST_SCHEMA = "hapa.language.current-refresh-job-list.v1"
DRY_RUN_SCHEMA = "hapa.language.current-refresh-job-plan.v1"
LEDGER_SCHEMA = "hapa.language.current-refresh-job-ledger.v1"
OPERATIONS = frozenset({"plan", "fetch", "build", "verify"})
CONTROL_ACTIONS = frozenset({"cancel", "resume", "recover"})
NETWORK_NONE = "none"
NETWORK_EXACT_WIKIMEDIA = "allow_exact_wikimedia_https"
NETWORK_AUTHORITIES = frozenset({NETWORK_NONE, NETWORK_EXACT_WIKIMEDIA})
JOB_STATES = frozenset(
    {
        "requested",
        "queued",
        "running",
        "partial",
        "cancelling",
        "cancelled",
        "failed",
        "blocked",
        "interrupted",
        "recovered",
        "complete",
    }
)
RUNNABLE_STATES = frozenset({"requested", "queued", "partial", "recovered"})
ACTIVE_STATES = frozenset(
    {"requested", "queued", "running", "partial", "cancelling", "recovered"}
)
RESUMABLE_STATES = frozenset({"cancelled", "failed", "blocked", "interrupted"})
TERMINAL_STATES = frozenset({"cancelled", "failed", "blocked", "complete"})
MUTATING_OPERATIONS = frozenset({"fetch", "build"})
CAPACITY_BLOCKING_OPERATIONS = frozenset({"fetch", "build"})
JOB_ID_RE = re.compile(r"current-refresh-job:sha256:[0-9a-f]{64}\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
SAFE_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
EVENT_NAME_RE = re.compile(r"([0-9]{20})-([0-9a-f]{64})\.json\Z")
SAFE_PUBLIC_TOKEN_RE = re.compile(r"[A-Za-z0-9._:>\-]{1,160}\Z")
SAFE_COUNT_KEY_RE = re.compile(r"[A-Za-z0-9._>\-]{1,96}\Z")
SNAPSHOT_ID_RE = re.compile(
    r"urn:hapa:language:wikidict-current-snapshot:sha256:[0-9a-f]{64}\Z"
)
LEASE_ID_RE = re.compile(r"lease:sha256:[0-9a-f]{64}\Z")
WORKER_ID_RE = re.compile(r"worker:sha256:[0-9a-f]{64}\Z")
MAX_EVENTS = 100_000
MAX_LIST_LIMIT = 100
MAX_PUBLIC_TRANSITIONS = 32
DEFAULT_LEASE_SECONDS = 30
DEFAULT_FETCH_STEP_BYTES = 64 * 1024 * 1024

_EVENT_FIELDS = frozenset(
    {
        "schema_version",
        "ledger_schema_version",
        "sequence",
        "event_id",
        "occurred_at",
        "previous_event_sha256",
        "job_id",
        "job_version",
        "event_type",
        "state",
        "operation",
        "command_sha256",
        "request_sha256",
        "request_command_sha256",
        "network_authority",
        "lease",
        "progress",
        "result",
        "error",
        "privacy_class",
        "export_class",
        "event_sha256",
    }
)

class CurrentRefreshJobError(RuntimeError):
    """Stable, adapter-safe denial at the durable-job boundary."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _render_time(value: datetime) -> str:
    return _utc(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    return _utc(parsed)


def _safe_key(value: Any) -> str:
    if not isinstance(value, str) or SAFE_KEY_RE.fullmatch(value) is None:
        raise CurrentRefreshJobError(
            "invalid_idempotency_key",
            "idempotency key must use 1-128 safe characters",
            400,
        )
    return value


def _job_id(key: str) -> str:
    return "current-refresh-job:sha256:" + hashlib.sha256(
        ("hapa.language.current-refresh-job\x00" + key).encode("utf-8")
    ).hexdigest()


def _request_id(key: str) -> str:
    return hashlib.sha256(
        ("hapa.language.current-refresh-job-request\x00" + key).encode("utf-8")
    ).hexdigest()


def _require_job_id(value: Any) -> str:
    if not isinstance(value, str) or JOB_ID_RE.fullmatch(value) is None:
        raise CurrentRefreshJobError("invalid_job_id", "job ID is invalid", 400)
    return value


def _bounded_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise CurrentRefreshJobError(
            "invalid_%s" % field,
            "%s must be an integer between %d and %d" % (field, minimum, maximum),
            400,
        )
    return value


def _closed(value: Mapping[str, Any], allowed: Sequence[str], label: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CurrentRefreshJobError("invalid_%s" % label, "%s must be an object" % label)
    if set(value) - set(allowed):
        raise CurrentRefreshJobError(
            "invalid_%s" % label, "%s contains unsupported fields" % label
        )
    return dict(value)


def _safe_progress(value: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    selected: Dict[str, Any] = {}
    phase = value.get("phase")
    if isinstance(phase, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(phase):
        selected["phase"] = phase
    for key, maximum in (
        ("basis_points", 10_000),
        ("member_index", 10_000),
        ("completed_members", 10_000),
        ("total_members", 10_000),
        ("current_member_bytes", (1 << 63) - 1),
        ("current_member_expected_bytes", (1 << 63) - 1),
    ):
        item = value.get(key)
        if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= maximum:
            selected[key] = item
    language = value.get("current_language")
    if language in LANGUAGES:
        selected["current_language"] = language
    table = value.get("current_table")
    if table == "dumpstatus" or table in TABLES:
        selected["current_table"] = table
    capacity_digest = value.get("capacity_receipt_sha256")
    if isinstance(capacity_digest, str) and HEX64_RE.fullmatch(capacity_digest):
        selected["capacity_receipt_sha256"] = capacity_digest
    for key in ("capacity_measured_at", "capacity_expires_at"):
        item = value.get(key)
        if _parse_time(item) is not None:
            selected[key] = item
    capacity_result = value.get("capacity_result")
    if isinstance(capacity_result, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(capacity_result):
        selected["capacity_result"] = capacity_result
    if isinstance(value.get("capacity_ok"), bool):
        selected["capacity_ok"] = value["capacity_ok"]
    return selected


def _safe_result(value: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    selected: Dict[str, Any] = {}
    operation = value.get("operation")
    if operation in OPERATIONS:
        selected["operation"] = operation
    status = value.get("status")
    if isinstance(status, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(status):
        selected["status"] = status
    snapshot_date = value.get("snapshot_date")
    if isinstance(snapshot_date, str) and re.fullmatch(r"[0-9]{8}", snapshot_date):
        selected["snapshot_date"] = snapshot_date
    decision_id = value.get("decision_id")
    if isinstance(decision_id, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(decision_id):
        selected["decision_id"] = decision_id
    for key in (
        "expected_records",
        "verified_records",
        "partial_records",
        "artifact_records",
        "compressed_bytes",
        "database_bytes",
        "deep_verified_snapshot_count",
    ):
        item = value.get(key)
        if (
            isinstance(item, int)
            and not isinstance(item, bool)
            and 0 <= item <= (1 << 63) - 1
        ):
            selected[key] = item
    for key in (
        "manifest_receipt_sha256",
        "semantic_digest",
        "snapshot_receipt_sha256",
    ):
        item = value.get(key)
        if isinstance(item, str) and HEX64_RE.fullmatch(item):
            selected[key] = item
    snapshot_id = value.get("snapshot_id")
    if isinstance(snapshot_id, str) and SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        selected["snapshot_id"] = snapshot_id
    for key in (
        "network_used",
        "activation_performed",
        "production_current_coverage_claimed",
        "lexical_equivalence_claimed",
        "accepted_for_teaching",
        "cancel_requested",
        "cancelled",
        "cancelled_before_phase",
        "cancelled_after_recovery",
        "cancel_arrived_after_phase_completion",
        "resumed",
        "recovered",
    ):
        if isinstance(value.get(key), bool):
            selected[key] = value[key]
    recovery_scope = value.get("recovery_scope")
    if isinstance(recovery_scope, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(recovery_scope):
        selected["recovery_scope"] = recovery_scope
    source_counts = value.get("counts")
    if isinstance(source_counts, Mapping):
        selected["counts"] = {
            key: int(item)
            for key, item in source_counts.items()
            if isinstance(key, str)
            and SAFE_COUNT_KEY_RE.fullmatch(key) is not None
            and isinstance(item, int)
            and not isinstance(item, bool)
            and item >= 0
        }
    snapshots = value.get("snapshots")
    if isinstance(snapshots, list):
        safe_snapshots: List[Dict[str, Any]] = []
        for row in snapshots[:128]:
            if not isinstance(row, Mapping):
                continue
            item: Dict[str, Any] = {}
            row_snapshot_id = row.get("snapshot_id")
            if isinstance(row_snapshot_id, str) and SNAPSHOT_ID_RE.fullmatch(row_snapshot_id):
                item["snapshot_id"] = row_snapshot_id
            for key in ("receipt_sha256", "semantic_digest"):
                digest = row.get(key)
                if isinstance(digest, str) and HEX64_RE.fullmatch(digest):
                    item[key] = digest
            if isinstance(row.get("synthetic_fixture"), bool):
                item["synthetic_fixture"] = row["synthetic_fixture"]
            truth_state = row.get("truth_state")
            if isinstance(truth_state, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(truth_state):
                item["truth_state"] = truth_state
            safe_snapshots.append(item)
        selected["snapshots"] = safe_snapshots
    return selected


def _safe_error(value: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    code = value.get("code")
    message = value.get("message")
    safe_code = (
        code
        if isinstance(code, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(code)
        else "worker_phase_failed"
    )
    safe_message = (
        message[:240]
        if isinstance(message, str)
        and message
        and all(ord(character) >= 0x20 for character in message)
        and "/" not in message
        and "\\" not in message
        and "file:" not in message.casefold()
        else "current-refresh worker phase failed"
    )
    return {
        "code": safe_code,
        "message": safe_message,
        "retryable": value.get("retryable") is True,
    }


def _safe_lease(value: Any) -> Optional[Dict[str, str]]:
    if not isinstance(value, Mapping) or set(value) != {
        "lease_id",
        "worker_id",
        "expires_at",
    }:
        return None
    lease_id = value.get("lease_id")
    worker_id = value.get("worker_id")
    expires_at = value.get("expires_at")
    if (
        not isinstance(lease_id, str)
        or LEASE_ID_RE.fullmatch(lease_id) is None
        or not isinstance(worker_id, str)
        or WORKER_ID_RE.fullmatch(worker_id) is None
        or _parse_time(expires_at) is None
    ):
        return None
    return {
        "lease_id": lease_id,
        "worker_id": worker_id,
        "expires_at": str(expires_at),
    }


def _write_all(descriptor: int, encoded: bytes) -> None:
    view = memoryview(encoded)
    while view:
        written = os.write(descriptor, view)
        if written < 1:
            raise OSError("short durable ledger write")
        view = view[written:]


def _read_json_file(path: Path, maximum: int = 2 * 1024 * 1024) -> Dict[str, Any]:
    try:
        details = path.lstat()
    except OSError as exc:
        raise CurrentRefreshJobError(
            "job_ledger_unavailable", "current-refresh job ledger is unavailable", 503
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_size > maximum
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise CurrentRefreshJobError(
            "job_ledger_unsafe", "current-refresh job ledger is unsafe", 503
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
        try:
            chunks: List[bytes] = []
            remaining = maximum + 1
            while remaining > 0:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        finally:
            os.close(descriptor)
        raw = b"".join(chunks)
        if len(raw) > maximum:
            raise ValueError("oversize")
        import json

        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise CurrentRefreshJobError(
            "job_ledger_invalid", "current-refresh job ledger does not verify", 503
        ) from exc
    if not isinstance(value, dict):
        raise CurrentRefreshJobError(
            "job_ledger_invalid", "current-refresh job ledger does not verify", 503
        )
    return value


def _real_directory(path: Path, *, create: bool) -> bool:
    try:
        details = path.lstat()
    except FileNotFoundError:
        if not create:
            return False
        try:
            os.mkdir(str(path), 0o700)
            details = path.lstat()
        except OSError as exc:
            raise CurrentRefreshJobError(
                "job_storage_unavailable", "current-refresh job storage is unavailable", 503
            ) from exc
    except OSError as exc:
        raise CurrentRefreshJobError(
            "job_storage_unavailable", "current-refresh job storage is unavailable", 503
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise CurrentRefreshJobError(
            "job_storage_unsafe", "current-refresh job storage is unsafe", 503
        )
    if create:
        os.chmod(str(path), 0o700)
    return True


@dataclass(frozen=True)
class JobStepResult:
    """One worker-safe phase result.

    ``done=False`` releases the lease and records a durable ``partial``
    checkpoint.  The next worker pass resumes from that checkpoint.
    """

    done: bool
    progress: Mapping[str, Any]
    result: Mapping[str, Any]


class CurrentRefreshJobBackend:
    """Production executor over only the exact ADR-locked refresh owners."""

    def __init__(self, state_root: Union[str, Path], *, fetch_step_bytes: int = DEFAULT_FETCH_STEP_BYTES) -> None:
        self.state_root = Path(state_root)
        self.fetch_step_bytes = _bounded_int(
            fetch_step_bytes, "fetch_step_bytes", 1024, 512 * 1024 * 1024
        )

    def preflight(self, _operation: str) -> Mapping[str, Any]:
        return capacity_preflight(self.state_root)

    @staticmethod
    def _common(operation: str) -> Dict[str, Any]:
        return {
            "operation": operation,
            "snapshot_date": SNAPSHOT_DATE,
            "production_current_coverage_claimed": False,
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
            "activation_performed": False,
        }

    def _fetch_members(self, acquirer: CurrentDumpAcquirer) -> List[Tuple[str, str]]:
        members: List[Tuple[str, str]] = []
        for language in LANGUAGES:
            members.append((language, "dumpstatus"))
            for table in TABLES:
                members.append((language, table))
        return members

    def _fetch(
        self, network_authority: str, checkpoint: Mapping[str, Any]
    ) -> JobStepResult:
        if network_authority != NETWORK_EXACT_WIKIMEDIA:
            raise CurrentRefreshJobError(
                "network_authority_required",
                "fetch requires explicit exact Wikimedia HTTPS authority",
                409,
            )
        acquirer = CurrentDumpAcquirer(self.state_root)
        members = self._fetch_members(acquirer)
        raw_index = checkpoint.get("member_index", 0)
        index = raw_index if isinstance(raw_index, int) and not isinstance(raw_index, bool) else 0
        if index < 0 or index > len(members):
            raise CurrentRefreshJobError(
                "job_checkpoint_invalid", "durable fetch checkpoint is invalid", 503
            )
        if index == len(members):
            status = acquirer.status()
            if status.get("complete") is not True:
                raise CurrentRefreshError(
                    "acquisition_closure_incomplete",
                    "exact source closure is incomplete after the final checkpoint",
                )
            result = {
                **self._common("fetch"),
                "status": "verified_source_closure",
                "expected_records": 24,
                "verified_records": int(status["verified_records"]),
                "partial_records": int(status["partial_records"]),
                "network_used": True,
            }
            return JobStepResult(
                True,
                {
                    "phase": "fetch",
                    "member_index": len(members),
                    "completed_members": len(members),
                    "total_members": len(members),
                    "basis_points": 10_000,
                },
                result,
            )
        language, table = members[index]
        if table == "dumpstatus":
            receipt = acquirer.acquire_dumpstatus(
                language,
                allow_network=True,
                byte_budget=self.fetch_step_bytes,
            )
        else:
            receipt = acquirer.acquire_artifact(
                language,
                table,
                allow_network=True,
                byte_budget=self.fetch_step_bytes,
            )
        verified = receipt.get("verified") is True
        next_index = index + 1 if verified else index
        spec = receipt.get("spec") if isinstance(receipt.get("spec"), Mapping) else {}
        expected = spec.get("expected_bytes")
        observed = receipt.get("observed_bytes")
        expected_bytes = int(expected) if isinstance(expected, int) and not isinstance(expected, bool) else 0
        observed_bytes = int(observed) if isinstance(observed, int) and not isinstance(observed, bool) else 0
        member_fraction = min(expected_bytes, observed_bytes) / expected_bytes if expected_bytes else 0.0
        basis_points = int(((index + member_fraction) * 10_000) / len(members))
        progress = {
            "phase": "fetch",
            "member_index": next_index,
            "completed_members": next_index,
            "total_members": len(members),
            "current_language": language,
            "current_table": table,
            "current_member_bytes": observed_bytes,
            "current_member_expected_bytes": expected_bytes,
            "basis_points": min(9_999, basis_points),
        }
        return JobStepResult(
            False,
            progress,
            {
                **self._common("fetch"),
                "status": "partial" if not verified else "member_verified",
                "network_used": True,
            },
        )

    def _verify(self) -> JobStepResult:
        status = CurrentDumpAcquirer(self.state_root).status()
        snapshot_root = self.state_root / "wikidict-current-refresh" / "snapshots" / "sha256"
        snapshots: List[Dict[str, Any]] = []
        if snapshot_root.exists():
            if snapshot_root.is_symlink() or not snapshot_root.is_dir():
                raise CurrentRefreshJobError(
                    "snapshot_storage_unsafe", "snapshot storage is unsafe", 503
                )
            for prefix in sorted(snapshot_root.iterdir(), key=lambda item: item.name):
                if prefix.is_symlink() or not prefix.is_dir() or not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
                    raise CurrentRefreshJobError(
                        "snapshot_storage_unsafe", "snapshot storage is unsafe", 503
                    )
                for candidate in sorted(prefix.iterdir(), key=lambda item: item.name):
                    if len(snapshots) >= 128:
                        raise CurrentRefreshJobError(
                            "snapshot_inventory_oversize", "snapshot inventory exceeds its bound", 503
                        )
                    with CurrentSnapshotQuery(candidate) as query:
                        receipt = query.receipt
                        snapshots.append(
                            {
                                "snapshot_id": receipt.get("snapshot_id"),
                                "receipt_sha256": receipt.get("receipt_digest"),
                                "semantic_digest": receipt.get("semantic_digest"),
                                "synthetic_fixture": receipt.get("synthetic_fixture") is True,
                                "truth_state": receipt.get("truth_state"),
                            }
                        )
        result = {
            **self._common("verify"),
            "status": "verified" if status.get("complete") and snapshots else "partial",
            "expected_records": 24,
            "verified_records": int(status.get("verified_records", 0)),
            "partial_records": int(status.get("partial_records", 0)),
            "deep_verified_snapshot_count": len(snapshots),
            "snapshots": snapshots,
            "network_used": False,
        }
        return JobStepResult(
            True,
            {"phase": "verify", "basis_points": 10_000},
            result,
        )

    def execute(
        self,
        operation: str,
        *,
        network_authority: str,
        checkpoint: Mapping[str, Any],
    ) -> JobStepResult:
        if operation == "plan":
            manifest = locked_manifest()
            result = {
                **self._common("plan"),
                "status": "planned",
                "decision_id": manifest["decision_id"],
                "expected_records": 24,
                "artifact_records": int(manifest["record_count"]),
                "compressed_bytes": int(manifest["compressed_bytes"]),
                "manifest_receipt_sha256": manifest["manifest_receipt_digest"],
                "network_used": False,
            }
            return JobStepResult(
                True, {"phase": "plan", "basis_points": 10_000}, result
            )
        if operation == "fetch":
            return self._fetch(network_authority, checkpoint)
        if operation == "build":
            receipt = CurrentRefreshBuilder(self.state_root).build_current()
            result = {
                **self._common("build"),
                "status": "complete_staged",
                "snapshot_id": receipt.get("snapshot_id"),
                "semantic_digest": receipt.get("semantic_digest"),
                "snapshot_receipt_sha256": receipt.get("receipt_digest"),
                "database_bytes": receipt.get("database_bytes"),
                "counts": dict(receipt.get("counts", {})),
                "network_used": False,
            }
            return JobStepResult(
                True, {"phase": "build", "basis_points": 10_000}, result
            )
        if operation == "verify":
            return self._verify()
        raise CurrentRefreshJobError("unsupported_operation", "operation is unsupported", 400)


class CurrentRefreshJobManager:
    """Append-only job ledger plus one cross-process leased worker."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        backend: Optional[Any] = None,
        clock: Optional[Callable[[], datetime]] = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        self.state_root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
        self.root = self.state_root / "data-foundation" / "current-refresh-jobs"
        self.events_root = self.root / "events"
        self.ledger_lock_path = self.root / "ledger.lock"
        self.worker_lock_path = self.root / "worker.lock"
        self.backend = backend or CurrentRefreshJobBackend(self.state_root)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lease_seconds = _bounded_int(lease_seconds, "lease_seconds", 2, 3600)
        self.worker_id = "worker:sha256:" + hashlib.sha256(
            (str(os.getpid()) + "\x00" + uuid.uuid4().hex).encode("ascii")
        ).hexdigest()
        self._thread_lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _now(self) -> datetime:
        return _utc(self.clock())

    def _roots(self, *, create: bool) -> bool:
        if not _real_directory(self.state_root, create=False):
            raise CurrentRefreshJobError(
                "job_storage_unavailable", "current-refresh job storage is unavailable", 503
            )
        foundation = self.state_root / "data-foundation"
        if not _real_directory(foundation, create=create):
            return False
        if not _real_directory(self.root, create=create):
            return False
        return _real_directory(self.events_root, create=create)

    def _event_paths(self) -> List[Path]:
        if not self._roots(create=False):
            return []
        paths: List[Tuple[int, Path]] = []
        for path in self.events_root.iterdir():
            if path.name.startswith(".incoming-"):
                continue
            match = EVENT_NAME_RE.fullmatch(path.name)
            if match is None:
                raise CurrentRefreshJobError(
                    "job_ledger_unsafe", "current-refresh job ledger is unsafe", 503
                )
            paths.append((int(match.group(1)), path))
        if len(paths) > MAX_EVENTS:
            raise CurrentRefreshJobError(
                "job_ledger_oversize", "current-refresh job ledger exceeds its bound", 503
            )
        paths.sort(key=lambda item: item[0])
        if [item[0] for item in paths] != list(range(1, len(paths) + 1)):
            raise CurrentRefreshJobError(
                "job_ledger_invalid", "current-refresh job ledger does not verify", 503
            )
        return [item[1] for item in paths]

    def _read_events(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        previous: Optional[str] = None
        job_versions: Dict[str, int] = {}
        for sequence, path in enumerate(self._event_paths(), 1):
            value = _read_json_file(path)
            basis = dict(value)
            supplied = basis.pop("event_sha256", None)
            address_basis = dict(basis)
            address_basis.pop("event_id", None)
            event_address = _digest(address_basis)
            match = EVENT_NAME_RE.fullmatch(path.name)
            if (
                set(value) != _EVENT_FIELDS
                or value.get("schema_version") != EVENT_SCHEMA
                or value.get("ledger_schema_version") != LEDGER_SCHEMA
                or value.get("sequence") != sequence
                or match is None
                or match.group(2) != supplied
                or supplied != _digest(basis)
                or value.get("previous_event_sha256") != previous
                or not isinstance(value.get("event_id"), str)
                or value.get("event_id")
                != "current-refresh-job-event:sha256:" + event_address
                or value.get("state") not in JOB_STATES
                or value.get("operation") not in OPERATIONS
                or value.get("network_authority") not in NETWORK_AUTHORITIES
                or _parse_time(value.get("occurred_at")) is None
                or not isinstance(value.get("event_type"), str)
                or SAFE_PUBLIC_TOKEN_RE.fullmatch(str(value.get("event_type"))) is None
                or not isinstance(value.get("job_id"), str)
                or JOB_ID_RE.fullmatch(str(value.get("job_id"))) is None
                or not isinstance(value.get("command_sha256"), str)
                or HEX64_RE.fullmatch(str(value.get("command_sha256"))) is None
                or value.get("privacy_class") != "local_private"
                or value.get("export_class") != "never"
            ):
                raise CurrentRefreshJobError(
                    "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                )
            lease = _safe_lease(value.get("lease"))
            if (
                (value.get("lease") is not None and lease is None)
                or ((value.get("state") in {"running", "cancelling"}) != (lease is not None))
                or (
                    value.get("progress") is not None
                    and (
                        not isinstance(value.get("progress"), Mapping)
                        or _safe_progress(value.get("progress")) != value.get("progress")
                    )
                )
                or (
                    value.get("result") is not None
                    and (
                        not isinstance(value.get("result"), Mapping)
                        or _safe_result(value.get("result")) != value.get("result")
                    )
                )
                or (
                    value.get("error") is not None
                    and (
                        not isinstance(value.get("error"), Mapping)
                        or _safe_error(value.get("error")) != value.get("error")
                    )
                )
            ):
                raise CurrentRefreshJobError(
                    "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                )
            job_id = str(value["job_id"])
            expected_version = job_versions.get(job_id, 0) + 1
            if value.get("job_version") != expected_version:
                raise CurrentRefreshJobError(
                    "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                )
            job_versions[job_id] = expected_version
            previous = str(supplied)
            events.append(value)
        return events

    @staticmethod
    def _aggregate(events: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
        jobs: Dict[str, Dict[str, Any]] = {}
        request_owners: Dict[str, str] = {}
        for event in events:
            job_id = str(event["job_id"])
            current = jobs.get(job_id)
            if current is None:
                current = {
                    "job_id": job_id,
                    "operation": event["operation"],
                    "command_sha256": event["command_sha256"],
                    "network_authority": event["network_authority"],
                    "created_at": event["occurred_at"],
                    "requests": {},
                    "transitions": [],
                    "progress": {},
                    "result": {},
                    "error": None,
                    "lease": None,
                }
                jobs[job_id] = current
            if (
                current["operation"] != event["operation"]
                or current["command_sha256"] != event["command_sha256"]
                or current["network_authority"] != event["network_authority"]
            ):
                raise CurrentRefreshJobError(
                    "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                )
            request_sha = event.get("request_sha256")
            request_command_sha = event.get("request_command_sha256")
            if request_sha is None and request_command_sha is not None:
                raise CurrentRefreshJobError(
                    "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                )
            if request_sha is not None:
                if (
                    not isinstance(request_sha, str)
                    or HEX64_RE.fullmatch(request_sha) is None
                    or not isinstance(request_command_sha, str)
                    or HEX64_RE.fullmatch(request_command_sha) is None
                ):
                    raise CurrentRefreshJobError(
                        "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                    )
                owner = request_owners.get(request_sha)
                if owner is not None and owner != job_id:
                    raise CurrentRefreshJobError(
                        "job_ledger_invalid", "current-refresh job ledger does not verify", 503
                    )
                request_owners[request_sha] = job_id
                record = {
                    "command_sha256": request_command_sha,
                    "job_version": event["job_version"],
                }
                previous = current["requests"].get(request_sha)
                if previous is not None:
                    if (
                        previous.get("command_sha256") != request_command_sha
                        or not isinstance(previous.get("job_version"), int)
                        or int(previous["job_version"]) >= int(event["job_version"])
                    ):
                        raise CurrentRefreshJobError(
                            "job_ledger_invalid",
                            "current-refresh job ledger does not verify",
                            503,
                        )
                current["requests"][request_sha] = record
            current["version"] = event["job_version"]
            current["state"] = event["state"]
            current["updated_at"] = event["occurred_at"]
            current["receipt_sha256"] = event["event_sha256"]
            current["lease"] = event.get("lease")
            if isinstance(event.get("progress"), Mapping):
                current["progress"] = dict(event["progress"])
            if isinstance(event.get("result"), Mapping) and event["result"]:
                current["result"] = dict(event["result"])
            current["error"] = dict(event["error"]) if isinstance(event.get("error"), Mapping) else None
            current["transitions"].append(
                {
                    "event_id": event["event_id"],
                    "version": event["job_version"],
                    "event_type": event["event_type"],
                    "state": event["state"],
                    "occurred_at": event["occurred_at"],
                    "receipt_sha256": event["event_sha256"],
                }
            )
        return jobs

    def _snapshot(self) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        events = self._read_events()
        return events, self._aggregate(events)

    def _ledger_lock(self) -> CrossProcessMutationLock:
        self._roots(create=True)
        return CrossProcessMutationLock(self.ledger_lock_path, timeout_seconds=5.0)

    def _append_locked(
        self,
        events: List[Dict[str, Any]],
        jobs: Dict[str, Dict[str, Any]],
        *,
        job_id: str,
        event_type: str,
        state: str,
        operation: str,
        command_sha256: str,
        network_authority: str,
        request_sha256: Optional[str] = None,
        request_command_sha256: Optional[str] = None,
        lease: Optional[Mapping[str, Any]] = None,
        progress: Optional[Mapping[str, Any]] = None,
        result: Optional[Mapping[str, Any]] = None,
        error: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if state not in JOB_STATES or operation not in OPERATIONS:
            raise CurrentRefreshJobError("job_transition_invalid", "job transition is invalid", 500)
        current = jobs.get(job_id)
        version = int(current.get("version", 0)) + 1 if current else 1
        basis: Dict[str, Any] = {
            "schema_version": EVENT_SCHEMA,
            "ledger_schema_version": LEDGER_SCHEMA,
            "sequence": len(events) + 1,
            "event_id": None,
            "occurred_at": _render_time(self._now()),
            "previous_event_sha256": events[-1]["event_sha256"] if events else None,
            "job_id": job_id,
            "job_version": version,
            "event_type": event_type,
            "state": state,
            "operation": operation,
            "command_sha256": command_sha256,
            "request_sha256": request_sha256,
            "request_command_sha256": request_command_sha256,
            "network_authority": network_authority,
            "lease": dict(lease) if lease is not None else None,
            "progress": _safe_progress(progress),
            "result": _safe_result(result),
            "error": _safe_error(error),
            "privacy_class": "local_private",
            "export_class": "never",
        }
        # The content address excludes event_id because event_id is derived from it.
        event_address_basis = dict(basis)
        event_address_basis.pop("event_id")
        address = _digest(event_address_basis)
        basis["event_id"] = "current-refresh-job-event:sha256:" + address
        event_sha = _digest(basis)
        value = {**basis, "event_sha256": event_sha}
        name = "%020d-%s.json" % (value["sequence"], event_sha)
        temporary = self.events_root / (".incoming-" + uuid.uuid4().hex)
        target = self.events_root / name
        encoded = (canonical_json(value) + "\n").encode("utf-8")
        descriptor = os.open(
            str(temporary),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(str(temporary), str(target))
        directory = os.open(
            str(self.events_root),
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        events.append(value)
        refreshed = self._aggregate(events)
        jobs.clear()
        jobs.update(refreshed)
        return value

    @staticmethod
    def _public(job: Mapping[str, Any], *, include_transitions: bool = True) -> Dict[str, Any]:
        lease = _safe_lease(job.get("lease"))
        value: Dict[str, Any] = {
            "ok": True,
            "schema_version": JOB_SCHEMA,
            "job_id": job.get("job_id"),
            "operation": job.get("operation"),
            "state": job.get("state"),
            "version": job.get("version"),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "network_authority": job.get("network_authority"),
            "network_authorized": job.get("network_authority") == NETWORK_EXACT_WIKIMEDIA,
            "progress": _safe_progress(job.get("progress")) or {},
            "result": _safe_result(job.get("result")) or {},
            "error": _safe_error(job.get("error")),
            "lease": {"expires_at": lease.get("expires_at")} if lease else None,
            "receipt_sha256": job.get("receipt_sha256"),
            "activation_performed": False,
            "production_current_coverage_claimed": False,
            "accepted_for_teaching": False,
            "privacy_class": "local_private",
            "export_class": "never",
        }
        if include_transitions:
            value["transitions"] = list(job.get("transitions", []))[-MAX_PUBLIC_TRANSITIONS:]
            value["transitions_bounded"] = len(job.get("transitions", [])) > MAX_PUBLIC_TRANSITIONS
        return value

    def _idempotent_replay(
        self,
        events: Sequence[Mapping[str, Any]],
        jobs: Mapping[str, Mapping[str, Any]],
        *,
        job_id: str,
        request_sha256: str,
        request_command_sha256: str,
        job_command_sha256: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        owner: Optional[str] = None
        record: Optional[Mapping[str, Any]] = None
        for candidate_id, candidate in jobs.items():
            requests = candidate.get("requests")
            if not isinstance(requests, Mapping) or request_sha256 not in requests:
                continue
            owner = candidate_id
            selected = requests[request_sha256]
            record = selected if isinstance(selected, Mapping) else None
            break
        if owner is None:
            return None
        if (
            owner != job_id
            or record is None
            or record.get("command_sha256") != request_command_sha256
            or (
                job_command_sha256 is not None
                and jobs[owner].get("command_sha256") != job_command_sha256
            )
        ):
            raise CurrentRefreshJobError(
                "idempotency_conflict",
                "idempotency key was already used for a different command",
                409,
            )
        version = record.get("job_version")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise CurrentRefreshJobError(
                "job_ledger_invalid", "current-refresh job ledger does not verify", 503
            )
        historical_events = [
            event
            for event in events
            if event.get("job_id") == owner
            and isinstance(event.get("job_version"), int)
            and int(event["job_version"]) <= version
        ]
        historical = self._aggregate(historical_events).get(owner)
        if historical is None or historical.get("version") != version:
            raise CurrentRefreshJobError(
                "job_ledger_invalid", "current-refresh job ledger does not verify", 503
            )
        replay = self._public(historical)
        replay["idempotent_replay"] = True
        return replay

    def list_jobs(self, *, limit: int = 50) -> Dict[str, Any]:
        limit = _bounded_int(limit, "limit", 1, MAX_LIST_LIMIT)
        _events, jobs = self._snapshot()
        selected = sorted(
            jobs.values(),
            key=lambda item: (str(item.get("created_at", "")), str(item.get("job_id", ""))),
            reverse=True,
        )
        return {
            "ok": True,
            "schema_version": JOB_LIST_SCHEMA,
            "items": [self._public(item, include_transitions=False) for item in selected[:limit]],
            "count": min(len(selected), limit),
            "total": len(selected),
            "limit": limit,
            "bounded": True,
            "results_redacted": True,
            "worker_model": "durable_background_lease_not_http_request",
        }

    def job(self, job_id: str) -> Dict[str, Any]:
        selected = _require_job_id(job_id)
        _events, jobs = self._snapshot()
        if selected not in jobs:
            raise CurrentRefreshJobError("job_not_found", "job was not found", 404)
        return self._public(jobs[selected])

    def submit(
        self,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        request = _closed(
            command,
            ("operation", "expected_state", "expected_version", "network_authority", "dry_run"),
            "job_command",
        )
        operation = request.get("operation")
        if operation not in OPERATIONS:
            raise CurrentRefreshJobError("unsupported_operation", "operation is unsupported", 400)
        network_authority = request.get("network_authority", NETWORK_NONE)
        if network_authority not in NETWORK_AUTHORITIES:
            raise CurrentRefreshJobError(
                "invalid_network_authority", "network authority is invalid", 400
            )
        if operation == "fetch" and network_authority != NETWORK_EXACT_WIKIMEDIA:
            raise CurrentRefreshJobError(
                "network_authority_required",
                "fetch requires explicit exact Wikimedia HTTPS authority",
                409,
            )
        if operation != "fetch" and network_authority != NETWORK_NONE:
            raise CurrentRefreshJobError(
                "network_authority_forbidden",
                "this operation does not accept network authority",
                400,
            )
        expected_state = request.get("expected_state", "absent")
        expected_version = request.get("expected_version", 0)
        if expected_state != "absent" or expected_version != 0:
            raise CurrentRefreshJobError(
                "stale_job_state", "new jobs require expected state absent and version zero", 409
            )
        dry_run = request.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise CurrentRefreshJobError("invalid_dry_run", "dry_run must be a boolean", 400)
        logical = {"operation": operation, "network_authority": network_authority}
        command_sha = _digest(logical)
        if dry_run:
            key = _safe_key(idempotency_key or "dry-run:%s" % operation)
            return {
                "ok": True,
                "schema_version": DRY_RUN_SCHEMA,
                "status": "validated_no_write",
                "dry_run": True,
                "job_id": _job_id(key),
                "operation": operation,
                "state": "requested",
                "version": 0,
                "network_authority": network_authority,
                "worker_started": False,
                "state_mutated": False,
                "activation_performed": False,
                "accepted_for_teaching": False,
            }
        key = _safe_key(idempotency_key)
        selected_job_id = _job_id(key)
        request_sha = _request_id(key)
        request_command_sha = _digest({"kind": "submit", **logical})
        try:
            with self._ledger_lock():
                events, jobs = self._snapshot()
                existing = jobs.get(selected_job_id)
                replay = self._idempotent_replay(
                    events,
                    jobs,
                    job_id=selected_job_id,
                    request_sha256=request_sha,
                    request_command_sha256=request_command_sha,
                    job_command_sha256=command_sha,
                )
                if replay is not None:
                    return replay
                if existing is not None:
                    raise CurrentRefreshJobError(
                        "idempotency_conflict",
                        "idempotency key was already used for a different command",
                        409,
                    )
                for other in jobs.values():
                    if other.get("state") not in ACTIVE_STATES:
                        continue
                    if other.get("operation") == operation or (
                        operation in MUTATING_OPERATIONS
                        and other.get("operation") in MUTATING_OPERATIONS
                    ):
                        raise CurrentRefreshJobError(
                            "job_conflict",
                            "a conflicting current-refresh job is already active",
                            409,
                        )
                self._append_locked(
                    events,
                    jobs,
                    job_id=selected_job_id,
                    event_type="job.requested",
                    state="requested",
                    operation=str(operation),
                    command_sha256=command_sha,
                    request_sha256=request_sha,
                    request_command_sha256=request_command_sha,
                    network_authority=str(network_authority),
                    progress={"phase": "requested", "basis_points": 0},
                )
                self._append_locked(
                    events,
                    jobs,
                    job_id=selected_job_id,
                    event_type="job.queued",
                    state="queued",
                    operation=str(operation),
                    command_sha256=command_sha,
                    request_sha256=request_sha,
                    request_command_sha256=request_command_sha,
                    network_authority=str(network_authority),
                    progress={"phase": "queued", "basis_points": 0},
                )
                result = self._public(jobs[selected_job_id])
                result["idempotent_replay"] = False
        except (MutationLockError, MutationLockTimeout) as exc:
            raise CurrentRefreshJobError(
                "job_ledger_conflict", "current-refresh job ledger is busy", 409
            ) from exc
        self._wake.set()
        return result

    def control(
        self,
        job_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        selected = _require_job_id(job_id)
        request = _closed(
            command,
            ("action", "expected_state", "expected_version", "dry_run"),
            "job_action",
        )
        action = request.get("action")
        if action not in CONTROL_ACTIONS:
            raise CurrentRefreshJobError("unsupported_action", "job action is unsupported", 400)
        expected_state = request.get("expected_state")
        if expected_state not in JOB_STATES:
            raise CurrentRefreshJobError("invalid_expected_state", "expected state is invalid", 400)
        expected_version = _bounded_int(request.get("expected_version"), "expected_version", 1, 1_000_000)
        dry_run = request.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise CurrentRefreshJobError("invalid_dry_run", "dry_run must be a boolean", 400)
        if idempotency_key is None and not dry_run:
            raise CurrentRefreshJobError(
                "idempotency_key_required",
                "idempotency key is required for stored mutations",
                400,
            )
        key = _safe_key(
            idempotency_key
            if idempotency_key is not None
            else "dry-run:%s:%s:%d" % (action, expected_state, expected_version)
        )
        request_sha = _request_id(key)
        request_command_sha = _digest(
            {
                "kind": "control",
                "job_id": selected,
                "action": action,
                "expected_state": expected_state,
                "expected_version": expected_version,
            }
        )
        try:
            with self._ledger_lock():
                events, jobs = self._snapshot()
                job = jobs.get(selected)
                if job is None:
                    raise CurrentRefreshJobError("job_not_found", "job was not found", 404)
                if not dry_run:
                    replay = self._idempotent_replay(
                        events,
                        jobs,
                        job_id=selected,
                        request_sha256=request_sha,
                        request_command_sha256=request_command_sha,
                        job_command_sha256=str(job["command_sha256"]),
                    )
                    if replay is not None:
                        return replay
                if job.get("state") != expected_state or job.get("version") != expected_version:
                    raise CurrentRefreshJobError(
                        "stale_job_state", "job state or version changed", 409
                    )
                operation = str(job["operation"])
                command_sha = str(job["command_sha256"])
                authority = str(job["network_authority"])
                if action == "cancel" and expected_state in {"complete", "cancelled"}:
                    code = (
                        "job_already_complete"
                        if expected_state == "complete"
                        else "job_already_cancelled"
                    )
                    message = (
                        "complete job cannot be cancelled"
                        if expected_state == "complete"
                        else "job is already cancelled"
                    )
                    raise CurrentRefreshJobError(code, message, 409)
                if action == "resume" and expected_state not in RESUMABLE_STATES:
                    raise CurrentRefreshJobError(
                        "job_not_resumable", "job is not in a resumable state", 409
                    )
                if action == "recover":
                    if expected_state in {"running", "cancelling"}:
                        lease = (
                            job.get("lease")
                            if isinstance(job.get("lease"), Mapping)
                            else {}
                        )
                        expiry = _parse_time(lease.get("expires_at"))
                        if expiry is None or expiry > self._now():
                            raise CurrentRefreshJobError(
                                "job_lease_conflict", "job lease is still active", 409
                            )
                    elif expected_state != "interrupted":
                        raise CurrentRefreshJobError(
                            "job_not_recoverable", "job is not in a recoverable state", 409
                        )
                if dry_run:
                    return {
                        "ok": True,
                        "schema_version": DRY_RUN_SCHEMA,
                        "status": "validated_no_write",
                        "dry_run": True,
                        "job_id": selected,
                        "operation": operation,
                        "action": action,
                        "state": expected_state,
                        "version": expected_version,
                        "network_authority": authority,
                        "worker_started": False,
                        "state_mutated": False,
                        "activation_performed": False,
                        "accepted_for_teaching": False,
                    }
                if action == "cancel":
                    next_state = "cancelling" if expected_state == "running" else "cancelled"
                    self._append_locked(
                        events,
                        jobs,
                        job_id=selected,
                        event_type="job.cancel_requested" if next_state == "cancelling" else "job.cancelled",
                        state=next_state,
                        operation=operation,
                        command_sha256=command_sha,
                        request_sha256=request_sha,
                        request_command_sha256=request_command_sha,
                        network_authority=authority,
                        lease=job.get("lease") if next_state == "cancelling" else None,
                        progress=job.get("progress"),
                        result={"cancel_requested": True, "activation_performed": False},
                    )
                elif action == "resume":
                    self._append_locked(
                        events,
                        jobs,
                        job_id=selected,
                        event_type="job.resumed",
                        state="queued",
                        operation=operation,
                        command_sha256=command_sha,
                        request_sha256=request_sha,
                        request_command_sha256=request_command_sha,
                        network_authority=authority,
                        progress=job.get("progress"),
                        result={"resumed": True, "activation_performed": False},
                    )
                else:
                    if expected_state == "interrupted":
                        pass
                    elif expected_state in {"running", "cancelling"}:
                        if expected_state == "cancelling":
                            self._append_locked(
                                events,
                                jobs,
                                job_id=selected,
                                event_type="job.cancelled_after_expired_lease",
                                state="cancelled",
                                operation=operation,
                                command_sha256=command_sha,
                                request_sha256=request_sha,
                                request_command_sha256=request_command_sha,
                                network_authority=authority,
                                progress=job.get("progress"),
                                result={"cancelled_after_recovery": True, "activation_performed": False},
                            )
                            result = self._public(jobs[selected])
                            result["idempotent_replay"] = False
                            return result
                    job = jobs[selected]
                    self._append_locked(
                        events,
                        jobs,
                        job_id=selected,
                        event_type="job.recovered",
                        state="recovered",
                        operation=operation,
                        command_sha256=command_sha,
                        request_sha256=request_sha,
                        request_command_sha256=request_command_sha,
                        network_authority=authority,
                        progress=job.get("progress"),
                        result={
                            "recovered": True,
                            "recovery_scope": "ledger_requeue_only_no_activation_or_staging_repair",
                            "activation_performed": False,
                        },
                    )
                result = self._public(jobs[selected])
                result["idempotent_replay"] = False
        except (MutationLockError, MutationLockTimeout) as exc:
            raise CurrentRefreshJobError(
                "job_ledger_conflict", "current-refresh job ledger is busy", 409
            ) from exc
        if action in {"resume", "recover"}:
            self._wake.set()
        return result

    def recover_expired(self) -> Dict[str, Any]:
        recovered: List[str] = []
        cancelled: List[str] = []
        try:
            with self._ledger_lock():
                events, jobs = self._snapshot()
                for selected in sorted(jobs):
                    job = jobs[selected]
                    if job.get("state") not in {"running", "cancelling"}:
                        continue
                    lease = job.get("lease") if isinstance(job.get("lease"), Mapping) else {}
                    expiry = _parse_time(lease.get("expires_at"))
                    if expiry is None or expiry > self._now():
                        continue
                    operation = str(job["operation"])
                    command_sha = str(job["command_sha256"])
                    authority = str(job["network_authority"])
                    self._append_locked(
                        events,
                        jobs,
                        job_id=selected,
                        event_type="job.interrupted",
                        state="interrupted",
                        operation=operation,
                        command_sha256=command_sha,
                        network_authority=authority,
                        progress=job.get("progress"),
                        error={
                            "code": "worker_lease_expired",
                            "message": "worker stopped before a durable phase acknowledgement",
                            "retryable": True,
                        },
                    )
                    if job.get("state") == "cancelling":
                        self._append_locked(
                            events,
                            jobs,
                            job_id=selected,
                            event_type="job.cancelled",
                            state="cancelled",
                            operation=operation,
                            command_sha256=command_sha,
                            network_authority=authority,
                            progress=jobs[selected].get("progress"),
                            result={"cancelled_after_recovery": True, "activation_performed": False},
                        )
                        cancelled.append(selected)
                    else:
                        self._append_locked(
                            events,
                            jobs,
                            job_id=selected,
                            event_type="job.recovered",
                            state="recovered",
                            operation=operation,
                            command_sha256=command_sha,
                            network_authority=authority,
                            progress=jobs[selected].get("progress"),
                            result={
                                "recovered": True,
                                "recovery_scope": "expired_lease_requeue_only",
                                "activation_performed": False,
                            },
                        )
                        recovered.append(selected)
        except (MutationLockError, MutationLockTimeout) as exc:
            raise CurrentRefreshJobError(
                "job_ledger_conflict", "current-refresh job ledger is busy", 409
            ) from exc
        if recovered:
            self._wake.set()
        return {
            "ok": True,
            "recovered_job_ids": recovered,
            "cancelled_job_ids": cancelled,
            "recovered_count": len(recovered),
            "cancelled_count": len(cancelled),
        }

    def _claim(self) -> Optional[Tuple[str, str]]:
        with self._ledger_lock():
            events, jobs = self._snapshot()
            candidates = sorted(
                (item for item in jobs.values() if item.get("state") in RUNNABLE_STATES),
                key=lambda item: (str(item.get("created_at", "")), str(item.get("job_id", ""))),
            )
            if not candidates:
                return None
            job = candidates[0]
            lease_id = "lease:sha256:" + hashlib.sha256(uuid.uuid4().bytes).hexdigest()
            lease = {
                "lease_id": lease_id,
                "worker_id": self.worker_id,
                "expires_at": _render_time(self._now() + timedelta(seconds=self.lease_seconds)),
            }
            self._append_locked(
                events,
                jobs,
                job_id=str(job["job_id"]),
                event_type="job.lease_acquired",
                state="running",
                operation=str(job["operation"]),
                command_sha256=str(job["command_sha256"]),
                network_authority=str(job["network_authority"]),
                lease=lease,
                progress=job.get("progress"),
            )
            return str(job["job_id"]), lease_id

    def _heartbeat(self, job_id: str, lease_id: str, stop: threading.Event) -> None:
        interval = max(1.0, self.lease_seconds / 3.0)
        while not stop.wait(interval):
            try:
                with self._ledger_lock():
                    events, jobs = self._snapshot()
                    job = jobs.get(job_id)
                    lease = job.get("lease") if job and isinstance(job.get("lease"), Mapping) else {}
                    if (
                        job is None
                        or job.get("state") not in {"running", "cancelling"}
                        or lease.get("lease_id") != lease_id
                    ):
                        return
                    renewed = {
                        "lease_id": lease_id,
                        "worker_id": self.worker_id,
                        "expires_at": _render_time(self._now() + timedelta(seconds=self.lease_seconds)),
                    }
                    self._append_locked(
                        events,
                        jobs,
                        job_id=job_id,
                        event_type="job.lease_renewed",
                        state=str(job["state"]),
                        operation=str(job["operation"]),
                        command_sha256=str(job["command_sha256"]),
                        network_authority=str(job["network_authority"]),
                        lease=renewed,
                        progress=job.get("progress"),
                    )
            except Exception:
                return

    @staticmethod
    def _safe_error(exc: BaseException) -> Tuple[str, str, int, bool]:
        if isinstance(exc, CurrentRefreshJobError):
            return exc.code, exc.message, exc.status, exc.status >= 500
        if isinstance(exc, CurrentRefreshError):
            retryable = exc.code in {
                "fetch_interrupted",
                "fetch_deadline_exceeded",
                "stream_truncated",
                "capacity_blocked",
                "capacity_preflight_failed",
            }
            return (
                exc.code,
                "current-refresh phase failed its closed integrity or capacity gate",
                409,
                retryable,
            )
        return (
            "worker_phase_failed",
            "current-refresh worker phase failed before a durable completion receipt",
            500,
            True,
        )

    def _finish_error(self, job_id: str, lease_id: str, exc: BaseException) -> Dict[str, Any]:
        code, message, _status, retryable = self._safe_error(exc)
        blocked = code.startswith("capacity_") or code in {
            "network_authority_required",
            "artifact_closure_incomplete",
            "dumpstatus_closure_incomplete",
        }
        with self._ledger_lock():
            events, jobs = self._snapshot()
            job = jobs.get(job_id)
            if job is None:
                raise CurrentRefreshJobError("job_not_found", "job was not found", 404)
            lease = job.get("lease") if isinstance(job.get("lease"), Mapping) else {}
            if lease.get("lease_id") != lease_id:
                raise CurrentRefreshJobError("job_lease_conflict", "job lease changed", 409)
            self._append_locked(
                events,
                jobs,
                job_id=job_id,
                event_type="job.blocked" if blocked else "job.failed",
                state="blocked" if blocked else "failed",
                operation=str(job["operation"]),
                command_sha256=str(job["command_sha256"]),
                network_authority=str(job["network_authority"]),
                progress=job.get("progress"),
                error={"code": code, "message": message, "retryable": retryable},
                result={"activation_performed": False},
            )
            return self._public(jobs[job_id])

    def _capacity_summary(self, report: Mapping[str, Any]) -> Dict[str, Any]:
        digest = report.get("receipt_digest")
        if not isinstance(digest, str) or HEX64_RE.fullmatch(digest) is None:
            raise CurrentRefreshJobError(
                "capacity_receipt_invalid", "capacity receipt does not verify", 503
            )
        if not capacity_receipt_is_live(report, at=self._now()):
            raise CurrentRefreshJobError(
                "capacity_receipt_stale", "phase-bound capacity receipt is stale", 409
            )
        return {
            "capacity_receipt_sha256": digest,
            "capacity_measured_at": report.get("measured_at"),
            "capacity_expires_at": report.get("expires_at"),
            "capacity_result": report.get("result"),
            "capacity_ok": report.get("ok") is True,
        }

    def run_once(self) -> Dict[str, Any]:
        self._roots(create=True)
        try:
            worker_lock = CrossProcessMutationLock(
                self.worker_lock_path, timeout_seconds=0.0
            )
            worker_lock.acquire()
        except (MutationLockError, MutationLockTimeout) as exc:
            raise CurrentRefreshJobError(
                "job_lease_conflict", "another current-refresh worker holds the lease", 409
            ) from exc
        try:
            claimed = self._claim()
            if claimed is None:
                return {
                    "ok": True,
                    "schema_version": "hapa.language.current-refresh-worker-pass.v1",
                    "status": "idle",
                    "job": None,
                }
            job_id, lease_id = claimed
            heartbeat_stop = threading.Event()
            heartbeat = threading.Thread(
                target=self._heartbeat,
                args=(job_id, lease_id, heartbeat_stop),
                name="hapa-current-refresh-heartbeat",
                daemon=True,
            )
            heartbeat.start()
            try:
                report = self.backend.preflight(self.job(job_id)["operation"])
                capacity = self._capacity_summary(report)
                before = self.job(job_id)
                if before["state"] == "cancelling":
                    step = JobStepResult(
                        False,
                        before.get("progress", {}),
                        {"cancelled_before_phase": True, "activation_performed": False},
                    )
                else:
                    if (
                        before["operation"] in CAPACITY_BLOCKING_OPERATIONS
                        and capacity["capacity_ok"] is not True
                    ):
                        raise CurrentRefreshJobError(
                            "capacity_blocked",
                            "current host is below a locked phase capacity gate",
                            409,
                        )
                    step = self.backend.execute(
                        before["operation"],
                        network_authority=before["network_authority"],
                        checkpoint=before.get("progress", {}),
                    )
                    if not isinstance(step, JobStepResult):
                        raise CurrentRefreshJobError(
                            "worker_result_invalid", "worker returned an invalid phase result", 500
                        )
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                return self._finish_error(job_id, lease_id, exc)
            finally:
                heartbeat_stop.set()
                heartbeat.join(timeout=2.0)

            with self._ledger_lock():
                events, jobs = self._snapshot()
                job = jobs.get(job_id)
                if job is None:
                    raise CurrentRefreshJobError("job_not_found", "job was not found", 404)
                lease = job.get("lease") if isinstance(job.get("lease"), Mapping) else {}
                if lease.get("lease_id") != lease_id:
                    raise CurrentRefreshJobError("job_lease_conflict", "job lease changed", 409)
                progress = {**dict(step.progress), **capacity}
                result = dict(step.result)
                if job.get("state") == "cancelling" and not step.done:
                    event_type = "job.cancelled"
                    state = "cancelled"
                    result = {**result, "cancelled": True, "activation_performed": False}
                elif step.done:
                    event_type = "job.completed"
                    state = "complete"
                    if job.get("state") == "cancelling":
                        result["cancel_arrived_after_phase_completion"] = True
                else:
                    event_type = "job.partial"
                    state = "partial"
                self._append_locked(
                    events,
                    jobs,
                    job_id=job_id,
                    event_type=event_type,
                    state=state,
                    operation=str(job["operation"]),
                    command_sha256=str(job["command_sha256"]),
                    network_authority=str(job["network_authority"]),
                    progress=progress,
                    result=result,
                )
                value = self._public(jobs[job_id])
            if value["state"] == "partial":
                self._wake.set()
            return value
        finally:
            worker_lock.release()

    def _loop(self) -> None:
        try:
            self.recover_expired()
        except CurrentRefreshJobError:
            pass
        while not self._stop.is_set():
            try:
                result = self.run_once()
                if result.get("status") == "idle":
                    self._wake.wait(1.0)
                    self._wake.clear()
                elif result.get("state") == "partial":
                    # Yield between bounded source chunks so controls can append.
                    time.sleep(0.01)
            except CurrentRefreshJobError as exc:
                if exc.code == "job_lease_conflict":
                    self._wake.wait(1.0)
                    self._wake.clear()
                else:
                    self._wake.wait(0.25)
                    self._wake.clear()
            except BaseException:
                return

    def start(self) -> Dict[str, Any]:
        self._roots(create=True)
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive():
                self._wake.set()
                return {"ok": True, "status": "already_running"}
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop,
                name="hapa-current-refresh-worker",
                daemon=True,
            )
            self._thread.start()
            self._wake.set()
            return {"ok": True, "status": "started"}

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        with self._thread_lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)


__all__ = [
    "CONTROL_ACTIONS",
    "CurrentRefreshJobBackend",
    "CurrentRefreshJobError",
    "CurrentRefreshJobManager",
    "DRY_RUN_SCHEMA",
    "JOB_LIST_SCHEMA",
    "JOB_SCHEMA",
    "JOB_STATES",
    "JobStepResult",
    "NETWORK_EXACT_WIKIMEDIA",
    "NETWORK_NONE",
    "OPERATIONS",
]
