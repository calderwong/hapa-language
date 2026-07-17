"""Durable operator jobs for the locked core-six Wiktionary acquisition.

The acquisition status projection remains read-only.  This module is the
separate mutation boundary: commands are closed, events are immutable files in
one hash chain, work is leased outside HTTP requests, and every public result
is a redacted projection of that ledger.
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

from .capacity_reservations import (
    CapacityReservationCoordinator,
    CapacityReservationError,
    capacity_control_root,
)
from .events import canonical_json
from .mutation_lock import (
    CrossProcessMutationLock,
    MutationLockError,
    MutationLockTimeout,
)
from .wiktionary_acquisition import (
    COHORT_RECEIPT_SCHEMA,
    EXPECTED_MEMBER_COUNT,
    EXPECTED_METADATA_TOTAL_BYTES,
    EXPECTED_TOTAL_BYTES,
    EXPECTED_XML_TOTAL_BYTES,
    INVENTORY_SCHEMA,
    LOCK_SHA256,
    LANGUAGES,
    MEMBER_RECEIPT_SCHEMA,
    MAX_CHUNK_BYTES,
    NETWORK_EXACT_WIKIMEDIA,
    NETWORK_NONE,
    RELATION_RECEIPT_SCHEMA,
    ROLES,
    SNAPSHOT_DATE,
    SOURCE_LOCK_ID,
    SOURCE_LOCK_SCHEMA,
    WiktionaryAcquirer,
    WiktionaryAcquisitionError,
    capacity_preflight,
    capacity_receipt_is_live,
    production_readiness,
)
from .source_locks import load_source_lock_bundle


EVENT_SCHEMA = "hapa.language.wiktionary-acquisition-job-event.v2"
JOB_SCHEMA = "hapa.language.wiktionary-acquisition-job.v2"
JOB_LIST_SCHEMA = "hapa.language.wiktionary-acquisition-job-list.v2"
DRY_RUN_SCHEMA = "hapa.language.wiktionary-acquisition-job-plan.v2"
LEDGER_SCHEMA = "hapa.language.wiktionary-acquisition-job-ledger.v2"
OPERATIONS = frozenset({"plan", "acquire", "verify"})
CONTROL_ACTIONS = frozenset({"cancel", "resume", "recover"})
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
MUTATING_OPERATIONS = frozenset({"acquire"})
CAPACITY_BLOCKING_OPERATIONS = frozenset({"acquire", "verify"})
JOB_ID_RE = re.compile(r"wiktionary-acquisition-job:sha256:[0-9a-f]{64}\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
SAFE_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
EVENT_NAME_RE = re.compile(r"([0-9]{20})-([0-9a-f]{64})\.json\Z")
SAFE_PUBLIC_TOKEN_RE = re.compile(r"[A-Za-z0-9._:>\-]{1,160}\Z")
LEASE_ID_RE = re.compile(r"lease:sha256:[0-9a-f]{64}\Z")
WORKER_ID_RE = re.compile(r"worker:sha256:[0-9a-f]{64}\Z")
MAX_EVENTS = 100_000


def _translate_capacity_error(
    error: CapacityReservationError, message: str
) -> WiktionaryAcquisitionError:
    """Keep nested operation/close evidence when crossing adapter domains."""

    translated = WiktionaryAcquisitionError(error.code, message, 409)
    original_code = getattr(error, "original_error_code", None)
    if isinstance(original_code, str) and original_code:
        translated.original_error_code = original_code  # type: ignore[attr-defined]
    cleanup = getattr(error, "cleanup_evidence", None)
    if isinstance(cleanup, Mapping):
        translated.cleanup_evidence = dict(cleanup)  # type: ignore[attr-defined]
    return translated
MAX_LIST_LIMIT = 100
MAX_PUBLIC_TRANSITIONS = 32
DEFAULT_LEASE_SECONDS = 30
DEFAULT_ACQUIRE_STEP_BYTES = 64 * 1024 * 1024
DEEP_VERIFICATION_SCHEMA = (
    "hapa.language.wiktionary-acquisition-deep-verification-evidence.v2"
)
DEEP_VERIFICATION_METHOD = (
    "canonical_18_member_6_relation_current_content_rehash_and_semantic_reparse"
)
PRODUCTION_VAULT_IDENTITY_SCHEMA = (
    "hapa.language.wiktionary-production-vault-identity.v1"
)
PRODUCTION_VAULT_NAMESPACE = "wiktionary-acquisition"
DEEP_TRUTH_STATE = "deep_verified_cohort_current_integrity_recomputed"
DEEP_EVIDENCE_REJECTED_STATUS = "integrity_evidence_rejected"
DEEP_EVIDENCE_REJECTED_TRUTH = "deep_verification_evidence_invalid"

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

class WiktionaryAcquisitionJobError(RuntimeError):
    """Stable, adapter-safe denial at the durable-job boundary."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _production_vault_identity() -> Dict[str, Any]:
    """Return the exact public identity of the only production custody vault.

    This is deliberately independent of a runtime vault object.  Both the
    backend and the ledger projection recompute this value, so a fixture vault
    cannot turn its internally self-consistent lock and receipt family into a
    production claim.
    """

    return {
        "schema": PRODUCTION_VAULT_IDENTITY_SCHEMA,
        "source_lock_id": SOURCE_LOCK_ID,
        "source_lock_schema": SOURCE_LOCK_SCHEMA,
        "source_lock_sha256": LOCK_SHA256,
        "synthetic": False,
        "member_receipt_schema": MEMBER_RECEIPT_SCHEMA,
        "relation_receipt_schema": RELATION_RECEIPT_SCHEMA,
        "inventory_schema": INVENTORY_SCHEMA,
        "cohort_receipt_schema": COHORT_RECEIPT_SCHEMA,
        "vault_namespace": PRODUCTION_VAULT_NAMESPACE,
        "snapshot_date": SNAPSHOT_DATE,
        "expected_members": EXPECTED_MEMBER_COUNT,
        "expected_relations": len(LANGUAGES),
        "expected_metadata_bytes": EXPECTED_METADATA_TOTAL_BYTES,
        "expected_xml_bytes": EXPECTED_XML_TOTAL_BYTES,
        "expected_total_bytes": EXPECTED_TOTAL_BYTES,
    }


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
        raise WiktionaryAcquisitionJobError(
            "invalid_idempotency_key",
            "idempotency key must use 1-128 safe characters",
            400,
        )
    return value


def _job_id(key: str) -> str:
    return "wiktionary-acquisition-job:sha256:" + hashlib.sha256(
        (
            "hapa.language.wiktionary-acquisition-job.v2\x00"
            + LOCK_SHA256
            + "\x00"
            + key
        ).encode("utf-8")
    ).hexdigest()


def _request_id(key: str) -> str:
    return hashlib.sha256(
        (
            "hapa.language.wiktionary-acquisition-job-request.v2\x00"
            + LOCK_SHA256
            + "\x00"
            + key
        ).encode("utf-8")
    ).hexdigest()


def _require_job_id(value: Any) -> str:
    if not isinstance(value, str) or JOB_ID_RE.fullmatch(value) is None:
        raise WiktionaryAcquisitionJobError("invalid_job_id", "job ID is invalid", 400)
    return value


def _bounded_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise WiktionaryAcquisitionJobError(
            "invalid_%s" % field,
            "%s must be an integer between %d and %d" % (field, minimum, maximum),
            400,
        )
    return value


def _closed(value: Mapping[str, Any], allowed: Sequence[str], label: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise WiktionaryAcquisitionJobError("invalid_%s" % label, "%s must be an object" % label)
    if set(value) - set(allowed):
        raise WiktionaryAcquisitionJobError(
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
    member_id = value.get("current_member_id")
    if isinstance(member_id, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(member_id):
        selected["current_member_id"] = member_id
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
    shared_digest = value.get("shared_capacity_receipt_sha256")
    if isinstance(shared_digest, str) and HEX64_RE.fullmatch(shared_digest):
        selected["shared_capacity_receipt_sha256"] = shared_digest
    for key in ("shared_capacity_measured_at", "shared_capacity_expires_at"):
        item = value.get(key)
        if _parse_time(item) is not None:
            selected[key] = item
    for key in (
        "shared_capacity_build_peak_bytes",
        "shared_capacity_untouched_reserve_bytes",
    ):
        item = value.get(key)
        if (
            isinstance(item, int)
            and not isinstance(item, bool)
            and 0 <= item <= (1 << 63) - 1
        ):
            selected[key] = item
    if isinstance(value.get("shared_capacity_reserved"), bool):
        selected["shared_capacity_reserved"] = value["shared_capacity_reserved"]
    return selected


def _safe_deep_verification(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, Mapping):
        return None
    fields = {
        "schema",
        "verification_method",
        "evidence_class",
        "source_lock_id",
        "source_lock_schema",
        "source_lock_sha256",
        "synthetic",
        "member_receipt_schema",
        "relation_receipt_schema",
        "inventory_schema",
        "cohort_receipt_schema",
        "vault_namespace",
        "vault_identity_sha256",
        "snapshot_date",
        "expected_members",
        "expected_relations",
        "expected_metadata_bytes",
        "expected_xml_bytes",
        "expected_total_bytes",
        "cohort_member_count",
        "cohort_relation_count",
        "cohort_expected_total_bytes",
        "cohort_observed_total_bytes",
        "cohort_receipt_sha256",
        "inventory_sha256",
        "relation_receipt_sha256s",
        "verified_members",
        "verified_relations",
        "readiness_sha256",
        "readiness_blockers",
        "current_content_rehashed",
        "publisher_metadata_revalidated",
        "xml_streams_reparsed",
        "publication_receipt_revalidated",
        "evidence_sha256",
    }
    relation_digests = value.get("relation_receipt_sha256s")
    blockers = value.get("readiness_blockers")
    identity = _production_vault_identity()
    if (
        set(value) != fields
        or value.get("schema") != DEEP_VERIFICATION_SCHEMA
        or value.get("verification_method") != DEEP_VERIFICATION_METHOD
        or value.get("evidence_class") != "production_custody"
        or value.get("source_lock_id") != SOURCE_LOCK_ID
        or value.get("source_lock_schema") != SOURCE_LOCK_SCHEMA
        or value.get("source_lock_sha256") != LOCK_SHA256
        or value.get("synthetic") is not False
        or value.get("member_receipt_schema") != MEMBER_RECEIPT_SCHEMA
        or value.get("relation_receipt_schema") != RELATION_RECEIPT_SCHEMA
        or value.get("inventory_schema") != INVENTORY_SCHEMA
        or value.get("cohort_receipt_schema") != COHORT_RECEIPT_SCHEMA
        or value.get("vault_namespace") != PRODUCTION_VAULT_NAMESPACE
        or value.get("vault_identity_sha256") != _digest(identity)
        or value.get("snapshot_date") != SNAPSHOT_DATE
        or value.get("expected_members") != EXPECTED_MEMBER_COUNT
        or value.get("expected_relations") != len(LANGUAGES)
        or value.get("expected_metadata_bytes") != EXPECTED_METADATA_TOTAL_BYTES
        or value.get("expected_xml_bytes") != EXPECTED_XML_TOTAL_BYTES
        or value.get("expected_total_bytes") != EXPECTED_TOTAL_BYTES
        or value.get("cohort_member_count") != EXPECTED_MEMBER_COUNT
        or value.get("cohort_relation_count") != len(LANGUAGES)
        or value.get("cohort_expected_total_bytes") != EXPECTED_TOTAL_BYTES
        or value.get("cohort_observed_total_bytes") != EXPECTED_TOTAL_BYTES
        or value.get("verified_members") != EXPECTED_MEMBER_COUNT
        or value.get("verified_relations") != len(LANGUAGES)
        or any(
            value.get(key) is not True
            for key in (
                "current_content_rehashed",
                "publisher_metadata_revalidated",
                "xml_streams_reparsed",
                "publication_receipt_revalidated",
            )
        )
        or not all(
            isinstance(value.get(key), str)
            and HEX64_RE.fullmatch(value[key]) is not None
            for key in (
                "source_lock_sha256",
                "vault_identity_sha256",
                "cohort_receipt_sha256",
                "inventory_sha256",
                "readiness_sha256",
                "evidence_sha256",
            )
        )
        or not isinstance(relation_digests, list)
        or len(relation_digests) != len(LANGUAGES)
        or not all(
            isinstance(item, str) and HEX64_RE.fullmatch(item) is not None
            for item in relation_digests
        )
        or not isinstance(blockers, list)
        or len(blockers) > 32
        or not all(
            isinstance(item, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(item) is not None
            for item in blockers
        )
    ):
        return None
    basis = {key: value[key] for key in fields if key != "evidence_sha256"}
    if value["evidence_sha256"] != _digest(basis):
        return None
    return dict(value)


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
    source_lock_id = value.get("source_lock_id")
    if source_lock_id == SOURCE_LOCK_ID:
        selected["source_lock_id"] = source_lock_id
    if value.get("source_lock_schema") == SOURCE_LOCK_SCHEMA:
        selected["source_lock_schema"] = SOURCE_LOCK_SCHEMA
    if value.get("synthetic") is False:
        selected["synthetic"] = False
    for key in (
        "expected_members",
        "expected_relations",
        "verified_members",
        "verified_relations",
        "partial_members",
        "quarantined_members",
        "missing_members",
        "expected_total_bytes",
        "expected_metadata_bytes",
        "expected_xml_bytes",
        "downloaded_bytes_lower_bound",
    ):
        item = value.get(key)
        if (
            isinstance(item, int)
            and not isinstance(item, bool)
            and 0 <= item <= (1 << 63) - 1
        ):
            selected[key] = item
    for key in (
        "source_lock_sha256",
        "cohort_receipt_sha256",
        "inventory_sha256",
        "readiness_sha256",
    ):
        item = value.get(key)
        if (
            isinstance(item, str)
            and HEX64_RE.fullmatch(item)
            and (key != "source_lock_sha256" or item == LOCK_SHA256)
        ):
            selected[key] = item
    for key in (
        "network_used",
        "activation_performed",
        "cohort_sealed",
        "queryable",
        "extraction_performed",
        "backup_verified",
        "promotion_allowed",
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
    truth_state = value.get("truth_state")
    if isinstance(truth_state, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(truth_state):
        selected["truth_state"] = truth_state
    blockers = value.get("readiness_blockers")
    if isinstance(blockers, list):
        selected["readiness_blockers"] = [
            item
            for item in blockers[:32]
            if isinstance(item, str) and SAFE_PUBLIC_TOKEN_RE.fullmatch(item)
        ]
    evidence = _safe_deep_verification(value.get("deep_verification"))
    deep_consistent = (
        evidence is not None
        and value.get("deep_verification_performed") is True
        and value.get("status") == "complete"
        and value.get("truth_state") == DEEP_TRUTH_STATE
        and value.get("source_lock_id") == SOURCE_LOCK_ID
        and value.get("source_lock_schema") == SOURCE_LOCK_SCHEMA
        and value.get("synthetic") is False
        and value.get("expected_members") == evidence["expected_members"]
        and value.get("expected_relations") == evidence["expected_relations"]
        and value.get("expected_metadata_bytes")
        == evidence["expected_metadata_bytes"]
        and value.get("expected_xml_bytes") == evidence["expected_xml_bytes"]
        and value.get("expected_total_bytes") == evidence["expected_total_bytes"]
        and value.get("cohort_sealed") is True
        and value.get("verified_members") == evidence["verified_members"]
        and value.get("verified_relations") == evidence["verified_relations"]
        and value.get("partial_members") == 0
        and value.get("quarantined_members") == 0
        and value.get("missing_members") == 0
        and value.get("downloaded_bytes_lower_bound")
        == evidence["expected_total_bytes"]
        and value.get("source_lock_sha256") == evidence["source_lock_sha256"]
        and value.get("cohort_receipt_sha256")
        == evidence["cohort_receipt_sha256"]
        and value.get("inventory_sha256") == evidence["inventory_sha256"]
        and value.get("readiness_sha256") == evidence["readiness_sha256"]
        and value.get("readiness_blockers") == evidence["readiness_blockers"]
    )
    if deep_consistent:
        selected["deep_verification_performed"] = True
        selected["deep_verification"] = evidence
    elif any(
        (
            value.get("deep_verification_performed") is True,
            value.get("cohort_sealed") is True,
            value.get("status") == "complete",
            value.get("truth_state") == DEEP_TRUTH_STATE,
            value.get("verified_members") == EXPECTED_MEMBER_COUNT,
            value.get("verified_relations") == len(LANGUAGES),
        )
    ):
        # A deep result is one evidence bundle.  Never preserve a persuasive
        # subset ("complete", 18/6 counts, or receipt digests) after any
        # identity, schema, count, digest, or hash mismatch.
        selected["status"] = DEEP_EVIDENCE_REJECTED_STATUS
        selected["truth_state"] = DEEP_EVIDENCE_REJECTED_TRUTH
        selected["verified_members"] = 0
        selected["verified_relations"] = 0
        selected["cohort_sealed"] = False
        for key in (
            "cohort_receipt_sha256",
            "inventory_sha256",
            "readiness_sha256",
            "readiness_blockers",
            "partial_members",
            "quarantined_members",
            "missing_members",
            "downloaded_bytes_lower_bound",
        ):
            selected.pop(key, None)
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
        else "wiktionary-acquisition worker phase failed"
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
        raise WiktionaryAcquisitionJobError(
            "job_ledger_unavailable", "wiktionary-acquisition job ledger is unavailable", 503
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_size > maximum
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise WiktionaryAcquisitionJobError(
            "job_ledger_unsafe", "wiktionary-acquisition job ledger is unsafe", 503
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
        raise WiktionaryAcquisitionJobError(
            "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
        ) from exc
    if not isinstance(value, dict):
        raise WiktionaryAcquisitionJobError(
            "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
            raise WiktionaryAcquisitionJobError(
                "job_storage_unavailable", "wiktionary-acquisition job storage is unavailable", 503
            ) from exc
    except OSError as exc:
        raise WiktionaryAcquisitionJobError(
            "job_storage_unavailable", "wiktionary-acquisition job storage is unavailable", 503
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise WiktionaryAcquisitionJobError(
            "job_storage_unsafe", "wiktionary-acquisition job storage is unsafe", 503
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
    capacity_reservation: Optional[Mapping[str, Any]] = None


class WiktionaryAcquisitionJobBackend:
    """Production executor over only the exact committed source lock."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        acquire_step_bytes: int = DEFAULT_ACQUIRE_STEP_BYTES,
        acquirer_factory: Optional[Callable[..., WiktionaryAcquirer]] = None,
        capacity_registry_root: Optional[Union[str, Path]] = None,
        capacity_coordinator: Optional[CapacityReservationCoordinator] = None,
    ) -> None:
        self.state_root = Path(
            os.path.abspath(os.fspath(Path(state_root).expanduser()))
        )
        self.capacity_registry_root = capacity_control_root(capacity_registry_root)
        if (
            self.state_root == self.capacity_registry_root
            or self.state_root in self.capacity_registry_root.parents
            or self.capacity_registry_root in self.state_root.parents
        ):
            raise WiktionaryAcquisitionJobError(
                "capacity_control_state_overlap",
                "capacity control storage must be disjoint from application state",
                503,
            )
        self._capacity_coordinator = capacity_coordinator
        self.acquire_step_bytes = _bounded_int(
            acquire_step_bytes, "acquire_step_bytes", 1024, 512 * 1024 * 1024
        )
        self._acquirer_factory = acquirer_factory or WiktionaryAcquirer

    def _new_acquirer(self, *, create: bool) -> WiktionaryAcquirer:
        return self._acquirer_factory(self.state_root, create=create)

    def _coordinator(self) -> CapacityReservationCoordinator:
        if self._capacity_coordinator is None:
            self._capacity_coordinator = CapacityReservationCoordinator(
                self.capacity_registry_root, create_registry=True
            )
        return self._capacity_coordinator

    def _reserve_acquisition(self) -> Any:
        caps = load_source_lock_bundle()["wiktionary"]["capacity"]["caps_bytes"]
        nonce = uuid.uuid4().hex
        return self._coordinator().acquire(
            target_path=self.state_root,
            operation_id="wiktionary-acquisition:" + nonce,
            operation_type="wiktionary_acquisition",
            build_peak_bytes=(
                EXPECTED_TOTAL_BYTES + int(caps["quarantine"]) + MAX_CHUNK_BYTES
            ),
            untouched_reserve_bytes=int(caps["untouched_reserve"]),
            idempotency_key="wiktionary-acquisition-step:" + nonce,
        )

    @staticmethod
    def _reservation_progress(reservation: Any, force: bool = False) -> None:
        try:
            reservation.check(force=force)
        except CapacityReservationError as exc:
            raise _translate_capacity_error(
                exc,
                "shared capacity reservation failed during Wiktionary acquisition",
            ) from exc

    @staticmethod
    def _reservation_summary(reservation: Any) -> Dict[str, Any]:
        receipt = reservation.receipt
        return {
            "shared_capacity_receipt_sha256": receipt["receipt_sha256"],
            "shared_capacity_measured_at": receipt["measured_at"],
            "shared_capacity_expires_at": receipt["expires_at"],
            "shared_capacity_build_peak_bytes": receipt["build_peak_bytes"],
            "shared_capacity_untouched_reserve_bytes": receipt[
                "untouched_reserve_bytes"
            ],
            "shared_capacity_reserved": True,
        }

    def preflight(self, operation: str) -> Mapping[str, Any]:
        if operation not in OPERATIONS:
            raise WiktionaryAcquisitionJobError(
                "unsupported_operation", "operation is unsupported", 400
            )
        return capacity_preflight(self.state_root, phase=operation)

    @staticmethod
    def _common(operation: str) -> Dict[str, Any]:
        return {
            "operation": operation,
            "snapshot_date": SNAPSHOT_DATE,
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_schema": SOURCE_LOCK_SCHEMA,
            "synthetic": False,
            "queryable": False,
            "extraction_performed": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "accepted_for_teaching": False,
            "activation_performed": False,
        }

    @staticmethod
    def _status_result(
        operation: str, status: Mapping[str, Any], *, network_used: bool
    ) -> Dict[str, Any]:
        readiness = (
            status.get("production_readiness")
            if isinstance(status.get("production_readiness"), Mapping)
            else {}
        )
        return {
            **WiktionaryAcquisitionJobBackend._common(operation),
            "status": status.get("truth_state", "not_started"),
            "source_lock_sha256": status.get("source_lock_sha256"),
            "expected_members": status.get("expected_members", EXPECTED_MEMBER_COUNT),
            "expected_relations": status.get("expected_relations", 6),
            "verified_members": status.get("verified_members", 0),
            "verified_relations": status.get("verified_relations", 0),
            "partial_members": status.get("partial_members", 0),
            "quarantined_members": status.get("quarantined_members", 0),
            "missing_members": status.get("missing_members", EXPECTED_MEMBER_COUNT),
            "expected_total_bytes": status.get(
                "expected_total_bytes", EXPECTED_TOTAL_BYTES
            ),
            "expected_metadata_bytes": status.get("expected_metadata_bytes", 0),
            "expected_xml_bytes": status.get("expected_xml_bytes", 0),
            "downloaded_bytes_lower_bound": status.get(
                "downloaded_bytes_lower_bound", 0
            ),
            "cohort_sealed": status.get("cohort_sealed") is True,
            "cohort_receipt_sha256": status.get("cohort_receipt_sha256"),
            "readiness_sha256": readiness.get("readiness_sha256"),
            "readiness_blockers": list(readiness.get("blockers", [])),
            "truth_state": status.get("truth_state", "not_started"),
            "network_used": network_used,
        }

    @staticmethod
    def _deep_verification_evidence(
        acquirer: WiktionaryAcquirer,
        receipt: Mapping[str, Any],
        readiness: Mapping[str, Any],
    ) -> Dict[str, Any]:
        vault = getattr(acquirer, "vault", None)
        source_lock = getattr(acquirer, "source_lock", None)
        specs = tuple(getattr(acquirer, "specs", ()))
        relation_digests = receipt.get("relation_receipt_sha256s")
        root = getattr(vault, "root", None)
        state_root = getattr(vault, "state_root", None)
        vault_identity = _production_vault_identity()
        receipt_fields = {
            "schema",
            "source_lock_id",
            "source_lock_schema",
            "source_lock_sha256",
            "synthetic",
            "snapshot_date",
            "member_count",
            "relation_count",
            "expected_total_bytes",
            "observed_total_bytes",
            "inventory_sha256",
            "relation_receipt_sha256s",
            "atomic_18_of_18_closure",
            "offline_revalidated",
            "verified",
            "queryable",
            "extraction_eligible",
            "backup_verified",
            "promotion_allowed",
            "rights",
            "truth_boundary",
            "receipt_sha256",
        }
        try:
            for spec in specs:
                spec.validate()
            canonical_receipt = vault.verified_cohort(deep=False)
        except (
            AttributeError,
            OSError,
            TypeError,
            ValueError,
            WiktionaryAcquisitionError,
        ) as exc:
            raise WiktionaryAcquisitionError(
                "production_custody_identity_invalid",
                "canonical production custody identity does not verify",
                503,
            ) from exc
        if (
            not isinstance(source_lock, Mapping)
            or source_lock.get("schema_version") != SOURCE_LOCK_SCHEMA
            or source_lock.get("lock_id") != SOURCE_LOCK_ID
            or source_lock.get("manifest_sha256") != LOCK_SHA256
            or source_lock.get("expected_total_bytes") != EXPECTED_TOTAL_BYTES
            or not isinstance(source_lock.get("custody"), Mapping)
            or source_lock["custody"].get("artifact_member_count")
            != EXPECTED_MEMBER_COUNT
            or source_lock["custody"].get("relation_count") != len(LANGUAGES)
            or source_lock["custody"].get("metadata_total_bytes")
            != EXPECTED_METADATA_TOTAL_BYTES
            or source_lock["custody"].get("xml_total_bytes")
            != EXPECTED_XML_TOTAL_BYTES
            or source_lock["custody"].get("cohort_total_bytes")
            != EXPECTED_TOTAL_BYTES
            or len(specs) != EXPECTED_MEMBER_COUNT
            or tuple(item.language for item in specs)
            != tuple(language for language in LANGUAGES for _role in range(3))
            or tuple(item.role for item in specs) != ROLES * len(LANGUAGES)
            or any(item.synthetic_fixture is not False for item in specs)
            or any(item.source_lock_id != SOURCE_LOCK_ID for item in specs)
            or any(item.source_lock_schema != SOURCE_LOCK_SCHEMA for item in specs)
            or any(item.source_lock_sha256 != LOCK_SHA256 for item in specs)
            or sum(item.expected_bytes for item in specs) != EXPECTED_TOTAL_BYTES
            or getattr(vault, "source_lock_id", None) != SOURCE_LOCK_ID
            or getattr(vault, "source_lock_schema", None) != SOURCE_LOCK_SCHEMA
            or getattr(vault, "source_lock_sha256", None) != LOCK_SHA256
            or getattr(vault, "synthetic_fixture", None) is not False
            or getattr(vault, "member_receipt_schema", None)
            != MEMBER_RECEIPT_SCHEMA
            or getattr(vault, "relation_receipt_schema", None)
            != RELATION_RECEIPT_SCHEMA
            or getattr(vault, "inventory_schema", None) != INVENTORY_SCHEMA
            or getattr(vault, "cohort_receipt_schema", None)
            != COHORT_RECEIPT_SCHEMA
            or getattr(vault, "expected_total_bytes", None) != EXPECTED_TOTAL_BYTES
            or not isinstance(root, Path)
            or not isinstance(state_root, Path)
            or root != state_root / PRODUCTION_VAULT_NAMESPACE
            or root.name != PRODUCTION_VAULT_NAMESPACE
            or canonical_receipt != receipt
            or set(receipt) != receipt_fields
            or receipt.get("schema") != COHORT_RECEIPT_SCHEMA
            or receipt.get("source_lock_id") != SOURCE_LOCK_ID
            or receipt.get("source_lock_schema") != SOURCE_LOCK_SCHEMA
            or receipt.get("source_lock_sha256") != LOCK_SHA256
            or receipt.get("synthetic") is not False
            or receipt.get("snapshot_date") != SNAPSHOT_DATE
            or receipt.get("verified") is not True
            or receipt.get("atomic_18_of_18_closure") is not True
            or receipt.get("offline_revalidated") is not True
            or receipt.get("member_count") != EXPECTED_MEMBER_COUNT
            or receipt.get("relation_count") != len(LANGUAGES)
            or receipt.get("expected_total_bytes") != EXPECTED_TOTAL_BYTES
            or receipt.get("observed_total_bytes") != EXPECTED_TOTAL_BYTES
            or receipt.get("queryable") is not False
            or receipt.get("extraction_eligible") is not False
            or receipt.get("backup_verified") is not False
            or receipt.get("promotion_allowed") is not False
            or not isinstance(receipt.get("receipt_sha256"), str)
            or HEX64_RE.fullmatch(receipt["receipt_sha256"]) is None
            or receipt.get("receipt_sha256")
            != _digest(
                {
                    key: item
                    for key, item in receipt.items()
                    if key != "receipt_sha256"
                }
            )
            or not isinstance(receipt.get("inventory_sha256"), str)
            or HEX64_RE.fullmatch(receipt["inventory_sha256"]) is None
            or not isinstance(relation_digests, list)
            or len(relation_digests) != len(LANGUAGES)
            or not all(
                isinstance(item, str) and HEX64_RE.fullmatch(item) is not None
                for item in relation_digests
            )
            or not isinstance(readiness.get("readiness_sha256"), str)
            or HEX64_RE.fullmatch(readiness["readiness_sha256"]) is None
            or readiness.get("readiness_sha256")
            != _digest(
                {
                    key: item
                    for key, item in readiness.items()
                    if key != "readiness_sha256"
                }
            )
            or not isinstance(readiness.get("blockers"), list)
            or len(readiness["blockers"]) > 32
            or not all(
                isinstance(item, str)
                and SAFE_PUBLIC_TOKEN_RE.fullmatch(item) is not None
                for item in readiness["blockers"]
            )
        ):
            raise WiktionaryAcquisitionError(
                "deep_verification_evidence_invalid",
                "canonical deep cohort evidence is incomplete",
                503,
            )
        basis = {
            "schema": DEEP_VERIFICATION_SCHEMA,
            "verification_method": DEEP_VERIFICATION_METHOD,
            "evidence_class": "production_custody",
            **{
                key: vault_identity[key]
                for key in (
                    "source_lock_id",
                    "source_lock_schema",
                    "source_lock_sha256",
                    "synthetic",
                    "member_receipt_schema",
                    "relation_receipt_schema",
                    "inventory_schema",
                    "cohort_receipt_schema",
                    "vault_namespace",
                    "snapshot_date",
                    "expected_members",
                    "expected_relations",
                    "expected_metadata_bytes",
                    "expected_xml_bytes",
                    "expected_total_bytes",
                )
            },
            "vault_identity_sha256": _digest(vault_identity),
            "cohort_member_count": receipt["member_count"],
            "cohort_relation_count": receipt["relation_count"],
            "cohort_expected_total_bytes": receipt["expected_total_bytes"],
            "cohort_observed_total_bytes": receipt["observed_total_bytes"],
            "cohort_receipt_sha256": receipt["receipt_sha256"],
            "inventory_sha256": receipt["inventory_sha256"],
            "relation_receipt_sha256s": list(relation_digests),
            "verified_members": EXPECTED_MEMBER_COUNT,
            "verified_relations": len(LANGUAGES),
            "readiness_sha256": readiness["readiness_sha256"],
            "readiness_blockers": list(readiness["blockers"]),
            "current_content_rehashed": True,
            "publisher_metadata_revalidated": True,
            "xml_streams_reparsed": True,
            "publication_receipt_revalidated": True,
        }
        return {**basis, "evidence_sha256": _digest(basis)}

    @classmethod
    def _deep_result(
        cls,
        operation: str,
        acquirer: WiktionaryAcquirer,
        status: Mapping[str, Any],
        receipt: Mapping[str, Any],
        *,
        network_used: bool,
    ) -> Dict[str, Any]:
        readiness = production_readiness(acquirer, cohort_present=True)
        evidence = cls._deep_verification_evidence(acquirer, receipt, readiness)
        result = cls._status_result(operation, status, network_used=network_used)
        result.update(
            {
                "status": "complete",
                "source_lock_id": SOURCE_LOCK_ID,
                "source_lock_schema": SOURCE_LOCK_SCHEMA,
                "source_lock_sha256": evidence["source_lock_sha256"],
                "synthetic": False,
                "expected_members": EXPECTED_MEMBER_COUNT,
                "expected_relations": len(LANGUAGES),
                "expected_total_bytes": EXPECTED_TOTAL_BYTES,
                "expected_metadata_bytes": EXPECTED_METADATA_TOTAL_BYTES,
                "expected_xml_bytes": EXPECTED_XML_TOTAL_BYTES,
                "verified_members": EXPECTED_MEMBER_COUNT,
                "verified_relations": len(LANGUAGES),
                "partial_members": 0,
                "quarantined_members": 0,
                "missing_members": 0,
                "downloaded_bytes_lower_bound": EXPECTED_TOTAL_BYTES,
                "cohort_sealed": True,
                "cohort_receipt_sha256": evidence["cohort_receipt_sha256"],
                "inventory_sha256": evidence["inventory_sha256"],
                "deep_verification_performed": True,
                "deep_verification": evidence,
                "readiness_sha256": readiness["readiness_sha256"],
                "readiness_blockers": list(readiness["blockers"]),
                "truth_state": DEEP_TRUTH_STATE,
            }
        )
        return result

    def _acquire(
        self, network_authority: str, checkpoint: Mapping[str, Any]
    ) -> JobStepResult:
        if network_authority != NETWORK_EXACT_WIKIMEDIA:
            raise WiktionaryAcquisitionJobError(
                "network_authority_required",
                "acquire requires explicit exact locked Wikimedia HTTPS authority",
                409,
            )
        try:
            with self._reserve_acquisition() as reservation:
                return self._acquire_reserved(
                    network_authority, checkpoint, reservation
                )
        except CapacityReservationError as exc:
            raise _translate_capacity_error(
                exc,
                "shared capacity reservation denied Wiktionary acquisition",
            ) from exc

    def _acquire_reserved(
        self,
        network_authority: str,
        checkpoint: Mapping[str, Any],
        reservation: Any,
    ) -> JobStepResult:
        reservation_summary = self._reservation_summary(reservation)
        self._reservation_progress(reservation, True)
        acquirer = self._new_acquirer(create=True)
        members = list(acquirer.specs)
        raw_index = checkpoint.get("member_index", 0)
        index = raw_index if isinstance(raw_index, int) and not isinstance(raw_index, bool) else 0
        if index < 0 or index > len(members):
            raise WiktionaryAcquisitionJobError(
                "job_checkpoint_invalid", "durable acquisition checkpoint is invalid", 503
            )
        if index == len(members):
            close_callback = getattr(reservation, "close", None)
            receipt = acquirer.seal_cohort(
                progress=lambda force=False: self._reservation_progress(
                    reservation, force
                ),
                capacity_close=(
                    close_callback if callable(close_callback) else None
                ),
            )
            status = acquirer.status()
            result = self._deep_result(
                "acquire", acquirer, status, receipt, network_used=True
            )
            return JobStepResult(
                True,
                {
                    "phase": "acquire",
                    "member_index": len(members),
                    "completed_members": len(members),
                    "total_members": len(members),
                    "basis_points": 10_000,
                },
                result,
                reservation_summary,
            )
        spec = members[index]
        acquire_options: Dict[str, Any] = {
            "allow_network": True,
            "byte_budget": self.acquire_step_bytes,
            "progress": lambda force=False: self._reservation_progress(
                reservation, force
            ),
        }
        close_callback = getattr(reservation, "close", None)
        if callable(close_callback):
            acquire_options["capacity_close"] = close_callback
        receipt = acquirer.acquire_artifact(spec.member_id, **acquire_options)
        verified = receipt.get("verified") is True
        if not verified:
            self._reservation_progress(reservation, True)
        next_index = index + 1 if verified else index
        expected = receipt.get("expected_bytes", spec.expected_bytes)
        observed = receipt.get("observed_bytes")
        expected_bytes = int(expected) if isinstance(expected, int) and not isinstance(expected, bool) else 0
        observed_bytes = int(observed) if isinstance(observed, int) and not isinstance(observed, bool) else 0
        member_fraction = min(expected_bytes, observed_bytes) / expected_bytes if expected_bytes else 0.0
        basis_points = int(((index + member_fraction) * 10_000) / len(members))
        progress = {
            "phase": "acquire",
            "member_index": next_index,
            "completed_members": next_index,
            "total_members": len(members),
            "current_language": spec.language,
            "current_member_id": spec.member_id,
            "current_member_bytes": observed_bytes,
            "current_member_expected_bytes": expected_bytes,
            "basis_points": min(9_999, basis_points),
        }
        return JobStepResult(
            False,
            progress,
            {
                **self._common("acquire"),
                "status": "partial" if not verified else "member_verified",
                "network_used": True,
            },
            reservation_summary,
        )

    def _verify(self) -> JobStepResult:
        acquirer = self._new_acquirer(create=False)
        receipt = acquirer.verify_cohort()
        status = acquirer.status()
        result = self._deep_result(
            "verify", acquirer, status, receipt, network_used=False
        )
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
            status = self._new_acquirer(create=True).status()
            result = self._status_result("plan", status, network_used=False)
            result["status"] = "planned"
            return JobStepResult(
                True, {"phase": "plan", "basis_points": 10_000}, result
            )
        if operation == "acquire":
            return self._acquire(network_authority, checkpoint)
        if operation == "verify":
            return self._verify()
        raise WiktionaryAcquisitionJobError("unsupported_operation", "operation is unsupported", 400)


class WiktionaryAcquisitionJobManager:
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
        self.root = self.state_root / "data-foundation" / "wiktionary-acquisition-jobs"
        self.events_root = self.root / "events"
        self.ledger_lock_path = self.root / "ledger.lock"
        self.worker_lock_path = self.root / "worker.lock"
        self.backend = backend or WiktionaryAcquisitionJobBackend(self.state_root)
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
            raise WiktionaryAcquisitionJobError(
                "job_storage_unavailable", "wiktionary-acquisition job storage is unavailable", 503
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
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_unsafe", "wiktionary-acquisition job ledger is unsafe", 503
                )
            paths.append((int(match.group(1)), path))
        if len(paths) > MAX_EVENTS:
            raise WiktionaryAcquisitionJobError(
                "job_ledger_oversize", "wiktionary-acquisition job ledger exceeds its bound", 503
            )
        paths.sort(key=lambda item: item[0])
        if [item[0] for item in paths] != list(range(1, len(paths) + 1)):
            raise WiktionaryAcquisitionJobError(
                "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
                != "wiktionary-acquisition-job-event:sha256:" + event_address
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
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
                )
            job_id = str(value["job_id"])
            expected_version = job_versions.get(job_id, 0) + 1
            if value.get("job_version") != expected_version:
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
                )
            request_sha = event.get("request_sha256")
            request_command_sha = event.get("request_command_sha256")
            if request_sha is None and request_command_sha is not None:
                raise WiktionaryAcquisitionJobError(
                    "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
                )
            if request_sha is not None:
                if (
                    not isinstance(request_sha, str)
                    or HEX64_RE.fullmatch(request_sha) is None
                    or not isinstance(request_command_sha, str)
                    or HEX64_RE.fullmatch(request_command_sha) is None
                ):
                    raise WiktionaryAcquisitionJobError(
                        "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
                    )
                owner = request_owners.get(request_sha)
                if owner is not None and owner != job_id:
                    raise WiktionaryAcquisitionJobError(
                        "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
                        raise WiktionaryAcquisitionJobError(
                            "job_ledger_invalid",
                            "wiktionary-acquisition job ledger does not verify",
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
            raise WiktionaryAcquisitionJobError("job_transition_invalid", "job transition is invalid", 500)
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
        basis["event_id"] = "wiktionary-acquisition-job-event:sha256:" + address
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
            "queryable": False,
            "extraction_performed": False,
            "backup_verified": False,
            "promotion_allowed": False,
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
            raise WiktionaryAcquisitionJobError(
                "idempotency_conflict",
                "idempotency key was already used for a different command",
                409,
            )
        version = record.get("job_version")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise WiktionaryAcquisitionJobError(
                "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
            raise WiktionaryAcquisitionJobError(
                "job_ledger_invalid", "wiktionary-acquisition job ledger does not verify", 503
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
            raise WiktionaryAcquisitionJobError("job_not_found", "job was not found", 404)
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
            raise WiktionaryAcquisitionJobError("unsupported_operation", "operation is unsupported", 400)
        network_authority = request.get("network_authority", NETWORK_NONE)
        if network_authority not in NETWORK_AUTHORITIES:
            raise WiktionaryAcquisitionJobError(
                "invalid_network_authority", "network authority is invalid", 400
            )
        if operation == "acquire" and network_authority != NETWORK_EXACT_WIKIMEDIA:
            raise WiktionaryAcquisitionJobError(
                "network_authority_required",
                "acquire requires explicit exact locked Wikimedia HTTPS authority",
                409,
            )
        if operation != "acquire" and network_authority != NETWORK_NONE:
            raise WiktionaryAcquisitionJobError(
                "network_authority_forbidden",
                "this operation does not accept network authority",
                400,
            )
        expected_state = request.get("expected_state", "absent")
        expected_version = request.get("expected_version", 0)
        if expected_state != "absent" or expected_version != 0:
            raise WiktionaryAcquisitionJobError(
                "stale_job_state", "new jobs require expected state absent and version zero", 409
            )
        dry_run = request.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise WiktionaryAcquisitionJobError("invalid_dry_run", "dry_run must be a boolean", 400)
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
                "queryable": False,
                "extraction_performed": False,
                "backup_verified": False,
                "promotion_allowed": False,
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
                    raise WiktionaryAcquisitionJobError(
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
                        raise WiktionaryAcquisitionJobError(
                            "job_conflict",
                            "a conflicting wiktionary-acquisition job is already active",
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
            raise WiktionaryAcquisitionJobError(
                "job_ledger_conflict", "wiktionary-acquisition job ledger is busy", 409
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
            raise WiktionaryAcquisitionJobError("unsupported_action", "job action is unsupported", 400)
        expected_state = request.get("expected_state")
        if expected_state not in JOB_STATES:
            raise WiktionaryAcquisitionJobError("invalid_expected_state", "expected state is invalid", 400)
        expected_version = _bounded_int(request.get("expected_version"), "expected_version", 1, 1_000_000)
        dry_run = request.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise WiktionaryAcquisitionJobError("invalid_dry_run", "dry_run must be a boolean", 400)
        if idempotency_key is None and not dry_run:
            raise WiktionaryAcquisitionJobError(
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
                    raise WiktionaryAcquisitionJobError("job_not_found", "job was not found", 404)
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
                    raise WiktionaryAcquisitionJobError(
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
                    raise WiktionaryAcquisitionJobError(code, message, 409)
                if action == "resume" and expected_state not in RESUMABLE_STATES:
                    raise WiktionaryAcquisitionJobError(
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
                            raise WiktionaryAcquisitionJobError(
                                "job_lease_conflict", "job lease is still active", 409
                            )
                    elif expected_state != "interrupted":
                        raise WiktionaryAcquisitionJobError(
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
            raise WiktionaryAcquisitionJobError(
                "job_ledger_conflict", "wiktionary-acquisition job ledger is busy", 409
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
            raise WiktionaryAcquisitionJobError(
                "job_ledger_conflict", "wiktionary-acquisition job ledger is busy", 409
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
        if isinstance(exc, WiktionaryAcquisitionJobError):
            return exc.code, exc.message, exc.status, exc.status >= 500
        if isinstance(exc, WiktionaryAcquisitionError):
            retryable = exc.code in {
                "fetch_interrupted",
                "fetch_deadline_exceeded",
                "stream_truncated",
                "acquisition_interrupted",
                "capacity_blocked",
                "capacity_preflight_failed",
            }
            return (
                exc.code,
                "wiktionary-acquisition phase failed its closed integrity or capacity gate",
                409,
                retryable,
            )
        return (
            "worker_phase_failed",
            "wiktionary-acquisition worker phase failed before a durable completion receipt",
            500,
            True,
        )

    def _finish_error(self, job_id: str, lease_id: str, exc: BaseException) -> Dict[str, Any]:
        code, message, _status, retryable = self._safe_error(exc)
        blocked = code.startswith("capacity_") or code in {
            "network_authority_required",
            "cohort_not_sealed",
            "cohort_incomplete",
            "acquisition_closure_incomplete",
        }
        with self._ledger_lock():
            events, jobs = self._snapshot()
            job = jobs.get(job_id)
            if job is None:
                raise WiktionaryAcquisitionJobError("job_not_found", "job was not found", 404)
            lease = job.get("lease") if isinstance(job.get("lease"), Mapping) else {}
            if lease.get("lease_id") != lease_id:
                raise WiktionaryAcquisitionJobError("job_lease_conflict", "job lease changed", 409)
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
        digest = report.get("receipt_sha256")
        if not isinstance(digest, str) or HEX64_RE.fullmatch(digest) is None:
            raise WiktionaryAcquisitionJobError(
                "capacity_receipt_invalid", "capacity receipt does not verify", 503
            )
        if not capacity_receipt_is_live(report, at=self._now()):
            raise WiktionaryAcquisitionJobError(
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
            raise WiktionaryAcquisitionJobError(
                "job_lease_conflict", "another wiktionary-acquisition worker holds the lease", 409
            ) from exc
        try:
            claimed = self._claim()
            if claimed is None:
                return {
                    "ok": True,
                    "schema_version": "hapa.language.wiktionary-acquisition-worker-pass.v1",
                    "status": "idle",
                    "job": None,
                }
            job_id, lease_id = claimed
            heartbeat_stop = threading.Event()
            heartbeat = threading.Thread(
                target=self._heartbeat,
                args=(job_id, lease_id, heartbeat_stop),
                name="hapa-wiktionary-acquisition-heartbeat",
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
                        raise WiktionaryAcquisitionJobError(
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
                        raise WiktionaryAcquisitionJobError(
                            "worker_result_invalid", "worker returned an invalid phase result", 500
                        )
                    if step.done and before["operation"] in {"acquire", "verify"}:
                        safe_deep = _safe_result(step.result)
                        if (
                            safe_deep is None
                            or safe_deep != dict(step.result)
                            or safe_deep.get("status") != "complete"
                            or safe_deep.get("truth_state") != DEEP_TRUTH_STATE
                            or safe_deep.get("cohort_sealed") is not True
                            or safe_deep.get("deep_verification_performed") is not True
                        ):
                            raise WiktionaryAcquisitionJobError(
                                "deep_verification_evidence_invalid",
                                "completed custody phase lacks one exact production evidence bundle",
                                503,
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
                    raise WiktionaryAcquisitionJobError("job_not_found", "job was not found", 404)
                lease = job.get("lease") if isinstance(job.get("lease"), Mapping) else {}
                if lease.get("lease_id") != lease_id:
                    raise WiktionaryAcquisitionJobError("job_lease_conflict", "job lease changed", 409)
                shared_capacity = (
                    dict(step.capacity_reservation)
                    if isinstance(step.capacity_reservation, Mapping)
                    else {}
                )
                progress = {**dict(step.progress), **capacity, **shared_capacity}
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
        except WiktionaryAcquisitionJobError:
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
            except WiktionaryAcquisitionJobError as exc:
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
                name="hapa-wiktionary-acquisition-worker",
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
    "WiktionaryAcquisitionJobBackend",
    "WiktionaryAcquisitionJobError",
    "WiktionaryAcquisitionJobManager",
    "DRY_RUN_SCHEMA",
    "JOB_LIST_SCHEMA",
    "JOB_SCHEMA",
    "JOB_STATES",
    "JobStepResult",
    "NETWORK_EXACT_WIKIMEDIA",
    "NETWORK_NONE",
    "OPERATIONS",
]
