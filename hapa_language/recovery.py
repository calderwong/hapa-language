"""Deterministic recovery-center projections over isolated peer snapshots.

This module is intentionally a narrow adapter around :mod:`peer_snapshots`.
It reads retained peer-cache bytes and dispatches only the cache's five local
workflow commands.  It never initializes/selects/pulls sync, consults learner
or recommendation state, creates publication intent, or claims a peer receipt.

Network availability, resident runtime availability, peer reachability,
publication intent, and peer acknowledgement are independent caller-supplied
facts.  None is inferred from another, and no browser ``navigator.onLine`` or
residentless/PWA capability is claimed.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from .events import canonical_json, sha256_hex
from .peer_snapshots import (
    COMMAND_SCHEMA,
    PeerSnapshotConflict,
    PeerSnapshotError,
    PeerSnapshotStore,
)


CONTEXT_SCHEMA = "hapa.language.recovery-context.v1"
RECORD_SCHEMA = "hapa.language.recovery-record.v1"
STATUS_SCHEMA = "hapa.language.recovery-status.v1"
DISPATCH_SCHEMA = "hapa.language.recovery-dispatch.v1"
ERROR_SCHEMA = "hapa.language.recovery-error.v1"

RECOVERY_STATES = (
    "ready",
    "unverified",
    "quarantined",
    "partial-gap",
    "partial-media",
    "conflict",
    "discarded",
    "materialized",
)
RECOVERY_OPERATIONS = frozenset({"verify", "materialize", "retry", "rebase", "discard"})

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CONTEXT_FIELDS = frozenset(
    {
        "schema_version",
        "network",
        "resident",
        "peer",
        "publication_intent",
        "peer_acknowledgement",
    }
)
_FACT_FIELDS = frozenset({"status", "source"})
_FACT_VALUES = {
    "network": frozenset({"available", "unavailable", "unknown"}),
    "resident": frozenset({"available", "unavailable", "unknown"}),
    "peer": frozenset({"reachable", "unreachable", "unknown"}),
    "publication_intent": frozenset({"none", "recorded", "unknown"}),
    "peer_acknowledgement": frozenset({"none", "acknowledged", "unknown"}),
}
_ERROR_MESSAGES = {
    "command_fields": "The recovery command has missing or unknown fields.",
    "command_operation": "That operation is outside the local recovery boundary.",
    "command_schema": "The recovery command schema is unsupported.",
    "context_conflict": "Supplied publication and acknowledgement facts conflict.",
    "context_fields": "The recovery context has missing or unknown fields.",
    "context_schema": "The recovery context schema is unsupported.",
    "context_status": "A supplied recovery capability has an unsupported state.",
    "idempotency_conflict": "That idempotency key already names a different command.",
    "replica_version_conflict": "The local replica changed; refresh before retrying.",
    "rebase_target_unavailable": "The exact retained rebase target is no longer available.",
    "snapshot_discarded": "The retained snapshot is discarded for local workflow use.",
    "snapshot_not_found": "The requested retained snapshot is not present.",
    "snapshot_not_verifiable": "Verified custody and complete, non-conflicting bytes are required.",
    "snapshot_not_verified": "Verify this ready snapshot before materializing it.",
}


class RecoveryError(ValueError):
    """A closed recovery context or command contract was rejected."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = str(code)
        self.message = str(message or _ERROR_MESSAGES.get(self.code, "Recovery request rejected."))
        super().__init__(self.code + ": " + self.message)


def _fail(code: str, message: str = "") -> None:
    raise RecoveryError(code, message)


def _exact(value: Any, fields: Set[str] | frozenset[str], *, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        _fail(code)
    keys = set(value)
    if keys != set(fields):
        _fail(code)
    return value


def _identifier(value: Any, *, maximum: int = 512) -> str:
    if not isinstance(value, str):
        _fail("command_fields")
    normalized = unicodedata.normalize("NFC", value)
    if not normalized or len(normalized) > maximum:
        _fail("command_fields")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        _fail("command_fields")
    return normalized


def _digest(value: Any) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        _fail("command_fields")
    return value


def _version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail("command_fields")
    return value


def unknown_recovery_context() -> Dict[str, Any]:
    """Return an explicit all-unknown context; unknown is never optimistic."""

    return {
        "schema_version": CONTEXT_SCHEMA,
        "network": {"status": "unknown", "source": "caller_supplied"},
        "resident": {"status": "unknown", "source": "caller_supplied"},
        "peer": {"status": "unknown", "source": "caller_supplied"},
        "publication_intent": {"status": "unknown", "source": "caller_supplied"},
        "peer_acknowledgement": {"status": "unknown", "source": "caller_supplied"},
    }


def validate_recovery_context(context: Mapping[str, Any]) -> Dict[str, Any]:
    item = _exact(context, _CONTEXT_FIELDS, code="context_fields")
    if item["schema_version"] != CONTEXT_SCHEMA:
        _fail("context_schema")
    normalized: Dict[str, Any] = {"schema_version": CONTEXT_SCHEMA}
    for name in (
        "network",
        "resident",
        "peer",
        "publication_intent",
        "peer_acknowledgement",
    ):
        fact = _exact(item[name], _FACT_FIELDS, code="context_fields")
        if fact["source"] != "caller_supplied" or fact["status"] not in _FACT_VALUES[name]:
            _fail("context_status")
        normalized[name] = {"status": fact["status"], "source": "caller_supplied"}
    if (
        normalized["publication_intent"]["status"] == "none"
        and normalized["peer_acknowledgement"]["status"] == "acknowledged"
    ):
        _fail("context_conflict")
    return normalized


def _command_fields(operation: str) -> frozenset[str]:
    base = {
        "schema_version",
        "operation",
        "idempotency_key",
        "replica_id",
        "expected_replica_version",
    }
    if operation in {"verify", "materialize", "discard"}:
        base.add("snapshot_digest")
    elif operation == "rebase":
        base.update({"snapshot_digest", "target_snapshot_digest"})
    elif operation == "retry":
        base.add("prior_operation_id")
    return frozenset(base)


def validate_recovery_command(command: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(command, Mapping):
        _fail("command_fields")
    operation = command.get("operation")
    if operation not in RECOVERY_OPERATIONS:
        _fail("command_operation")
    item = _exact(command, _command_fields(operation), code="command_fields")
    if item["schema_version"] != COMMAND_SCHEMA:
        _fail("command_schema")
    normalized: Dict[str, Any] = {
        "schema_version": COMMAND_SCHEMA,
        "operation": operation,
        "idempotency_key": _identifier(item["idempotency_key"], maximum=128),
        "replica_id": _identifier(item["replica_id"]),
        "expected_replica_version": _version(item["expected_replica_version"]),
    }
    if "snapshot_digest" in item:
        normalized["snapshot_digest"] = _digest(item["snapshot_digest"])
    if operation == "rebase":
        normalized["target_snapshot_digest"] = _digest(item["target_snapshot_digest"])
        if normalized["target_snapshot_digest"] == normalized["snapshot_digest"]:
            _fail("command_fields")
    if operation == "retry":
        operation_id = _identifier(item["prior_operation_id"])
        if not operation_id.startswith("urn:hapa:language:peer-operation:"):
            _fail("command_fields")
        normalized["prior_operation_id"] = operation_id
    return normalized


def build_recovery_command(
    operation: str,
    *,
    idempotency_key: str,
    replica_id: str,
    expected_replica_version: int,
    snapshot_digest: Optional[str] = None,
    target_snapshot_digest: Optional[str] = None,
    prior_operation_id: Optional[str] = None,
) -> Dict[str, Any]:
    if operation in {"verify", "materialize", "discard"}:
        if target_snapshot_digest is not None or prior_operation_id is not None:
            _fail("command_fields")
    elif operation == "rebase":
        if prior_operation_id is not None:
            _fail("command_fields")
    elif operation == "retry":
        if snapshot_digest is not None or target_snapshot_digest is not None:
            _fail("command_fields")
    command: Dict[str, Any] = {
        "schema_version": COMMAND_SCHEMA,
        "operation": operation,
        "idempotency_key": idempotency_key,
        "replica_id": replica_id,
        "expected_replica_version": expected_replica_version,
    }
    if operation in {"verify", "materialize", "discard"}:
        command["snapshot_digest"] = snapshot_digest
    elif operation == "rebase":
        command["snapshot_digest"] = snapshot_digest
        command["target_snapshot_digest"] = target_snapshot_digest
    elif operation == "retry":
        command["prior_operation_id"] = prior_operation_id
    return validate_recovery_command(command)


def recovery_error_payload(error: BaseException) -> Dict[str, Any]:
    """Return a minimized truthful error without claiming an external effect."""

    if isinstance(error, (RecoveryError, PeerSnapshotError, PeerSnapshotConflict)):
        code = error.code
    else:
        code = "recovery_internal_error"
    if isinstance(error, PeerSnapshotConflict):
        category = "conflict"
    elif isinstance(error, RecoveryError):
        category = "contract"
    elif isinstance(error, PeerSnapshotError):
        category = "storage"
    else:
        category = "internal"
    return {
        "schema_version": ERROR_SCHEMA,
        "error": {
            "code": code,
            "category": category,
            "message": _ERROR_MESSAGES.get(code, "Recovery request failed without an external effect."),
            "retryable_after_refresh": code == "replica_version_conflict",
        },
        "effects": {
            "sync_started": False,
            "network_attempted": False,
            "recommendations_changed": False,
            "learner_ledger_changed": False,
            "publication_intent_changed": False,
            "peer_acknowledgement_changed": False,
        },
    }


class RecoveryCenter:
    """Read and locally annotate retained peer snapshots without syncing."""

    def __init__(self, store: PeerSnapshotStore) -> None:
        self.store = store

    @staticmethod
    def _external_readiness(context: Mapping[str, Any]) -> Dict[str, Any]:
        network_ready = context["network"]["status"] == "available"
        resident_ready = context["resident"]["status"] == "available"
        peer_ready = context["peer"]["status"] == "reachable"
        return {
            "network_available": network_ready,
            "resident_available": resident_ready,
            "peer_reachable": peer_ready,
            "all_supplied_ready": network_ready and resident_ready and peer_ready,
        }

    @staticmethod
    def _project_loaded(
        loaded: Mapping[str, Any],
        context: Mapping[str, Any],
        *,
        replica_current_version: int,
        rebase_targets: Sequence[Mapping[str, Any]] = (),
    ) -> Dict[str, Any]:
        snapshot = loaded["snapshot"]
        analysis = loaded["analysis"]
        local_state = loaded["state"]
        gaps = list(analysis["gap_digests"])
        missing_media = list(analysis["missing_media_digests"])
        heads = list(analysis["head_digests"])
        custody = analysis["custody_verification"]

        conditions: Set[str] = set()
        if custody == "quarantined":
            conditions.add("quarantined")
        elif custody != "verified":
            conditions.add("unverified")
        if gaps:
            conditions.add("partial-gap")
        if missing_media:
            conditions.add("partial-media")
        if len(heads) > 1:
            conditions.add("conflict")

        if local_state["discarded"]:
            state = "discarded"
            conditions.add("discarded")
        elif local_state["materialized"]:
            state = "materialized"
            conditions.add("materialized")
        elif custody == "quarantined":
            state = "quarantined"
        elif custody != "verified":
            state = "unverified"
        elif gaps:
            state = "partial-gap"
        elif missing_media:
            state = "partial-media"
        elif len(heads) > 1:
            state = "conflict"
        else:
            state = "ready"
            conditions.add("ready")

        ordered_conditions = [value for value in RECOVERY_STATES if value in conditions]
        locally_verified = bool(local_state["verified"])
        is_ready_bytes = (
            custody == "verified" and not gaps and not missing_media and len(heads) <= 1
        )
        can_verify = (
            state == "ready"
            and is_ready_bytes
            and not locally_verified
            and not local_state["discarded"]
        )
        can_materialize = (
            state == "ready"
            and is_ready_bytes
            and locally_verified
            and not local_state["discarded"]
            and not local_state["materialized"]
        )

        record: Dict[str, Any] = {
            "schema_version": RECORD_SCHEMA,
            "snapshot_digest": loaded["snapshot_digest"],
            "replica_id": snapshot["replica_id"],
            "replica_version": snapshot["replica_version"],
            "replica_current_version": replica_current_version,
            "source_peer_id": snapshot["source_peer_id"],
            "state": state,
            "conditions": ordered_conditions,
            "retained_local_record": True,
            "inspectable": True,
            "truth": {
                "local_committed_bytes": "present",
                "byte_integrity": "validated_on_this_read",
                "custody_verification": custody,
                "local_verification": "verified" if locally_verified else "not_verified",
                "materialized_reconstruction": (
                    "present" if local_state["materialized"] else "not_materialized"
                ),
                "publication_intent": context["publication_intent"]["status"],
                "peer_acknowledgement": context["peer_acknowledgement"]["status"],
            },
            "labels": {
                "gaps": [
                    {
                        "digest": digest,
                        "label": "Missing ancestry object: sha256:" + digest,
                    }
                    for digest in gaps
                ],
                "missing_media": [
                    {
                        "digest": digest,
                        "label": "Missing required media: sha256:" + digest,
                    }
                    for digest in missing_media
                ],
                "heads": [
                    {
                        "digest": digest,
                        "label": (
                            "Competing head: sha256:" if len(heads) > 1 else "Selected head: sha256:"
                        )
                        + digest,
                    }
                    for digest in heads
                ],
            },
            "actions": {
                "verify": {
                    "eligible": can_verify,
                    "effect": "local_trust_state_only",
                },
                "materialize": {
                    "eligible": can_materialize,
                    "effect": "local_reconstruction_state_only",
                },
                "retry": {
                    "eligible": False,
                    "requires_prior_operation": True,
                    "effect": "record_local_retry_only",
                },
                "rebase": {
                    "eligible": bool(rebase_targets) and not local_state["discarded"],
                    "effect": "record_local_rebase_only",
                    "targets": [dict(target) for target in rebase_targets],
                },
                "discard": {
                    "eligible": not local_state["discarded"],
                    "effect": "local_workflow_state_only_bytes_retained",
                },
            },
        }
        digest_seed = copy.deepcopy(record)
        record["record_digest"] = sha256_hex(canonical_json(digest_seed))
        return record

    def detail(self, snapshot_digest: str, *, context: Mapping[str, Any]) -> Dict[str, Any]:
        normalized_context = validate_recovery_context(context)
        digest = _digest(snapshot_digest)
        loaded = self.store.get_snapshot(digest)
        replica_id = loaded["snapshot"]["replica_id"]
        current_versions = {
            item["replica_id"]: item["replica_version"]
            for item in self.store.replicas()
        }
        targets = [
            {
                "snapshot_digest": summary["snapshot_digest"],
                "replica_version": summary["replica_version"],
                "label": "Retained rebase target: sha256:" + summary["snapshot_digest"],
            }
            for summary in self.store.list_snapshots(
                replica_id=replica_id, include_discarded=False
            )
            if summary["snapshot_digest"] != digest
        ]
        targets.sort(key=lambda value: (value["replica_version"], value["snapshot_digest"]))
        return self._project_loaded(
            loaded,
            normalized_context,
            replica_current_version=current_versions[replica_id],
            rebase_targets=targets,
        )

    def status(self, *, context: Mapping[str, Any]) -> Dict[str, Any]:
        normalized_context = validate_recovery_context(context)
        summaries = self.store.list_snapshots(include_discarded=True)
        current_versions = {
            item["replica_id"]: item["replica_version"]
            for item in self.store.replicas()
        }
        records = []
        for summary in summaries:
            targets = [
                {
                    "snapshot_digest": candidate["snapshot_digest"],
                    "replica_version": candidate["replica_version"],
                    "label": "Retained rebase target: sha256:"
                    + candidate["snapshot_digest"],
                }
                for candidate in summaries
                if candidate["replica_id"] == summary["replica_id"]
                and candidate["snapshot_digest"] != summary["snapshot_digest"]
                and not candidate["state"]["discarded"]
            ]
            targets.sort(
                key=lambda value: (value["replica_version"], value["snapshot_digest"])
            )
            records.append(
                self._project_loaded(
                    self.store.get_snapshot(summary["snapshot_digest"]),
                    normalized_context,
                    replica_current_version=current_versions[summary["replica_id"]],
                    rebase_targets=targets,
                )
            )
        records.sort(
            key=lambda value: (
                value["replica_id"],
                value["replica_version"],
                value["snapshot_digest"],
            )
        )
        counts = {state: 0 for state in RECOVERY_STATES}
        for record in records:
            counts[record["state"]] += 1
        status: Dict[str, Any] = {
            "schema_version": STATUS_SCHEMA,
            "context": normalized_context,
            "external_retry_readiness": self._external_readiness(normalized_context),
            "offline_claims": {
                "scope": "stored_snapshot_reads_only",
                "pwa": "not_claimed",
                "residentless": "not_claimed",
                "navigator_online_used": False,
            },
            "counts": counts,
            "records": records,
        }
        status["projection_digest"] = sha256_hex(canonical_json(status))
        return status

    def dispatch(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = validate_recovery_command(command)
        result = self.store.apply_command(normalized)
        dispatch: Dict[str, Any] = {
            "schema_version": DISPATCH_SCHEMA,
            "command": normalized,
            "result": result,
            "effects": {
                "peer_snapshot_command_recorded": not bool(result.get("idempotent")),
                "sync_started": False,
                "network_attempted": False,
                "recommendations_changed": False,
                "learner_ledger_changed": False,
                "publication_intent_changed": False,
                "peer_acknowledgement_changed": False,
            },
        }
        dispatch["dispatch_digest"] = sha256_hex(canonical_json(dispatch))
        return dispatch


__all__ = [
    "CONTEXT_SCHEMA",
    "DISPATCH_SCHEMA",
    "ERROR_SCHEMA",
    "RECORD_SCHEMA",
    "RECOVERY_OPERATIONS",
    "RECOVERY_STATES",
    "RecoveryCenter",
    "RecoveryError",
    "STATUS_SCHEMA",
    "build_recovery_command",
    "recovery_error_payload",
    "unknown_recovery_context",
    "validate_recovery_command",
    "validate_recovery_context",
]
