"""Application-core orchestration for the optional Hypercore adapter.

This module is deliberately independent of the HTTP and CLI adapters.  It
owns request validation, runtime truth, error sanitization, and the narrow
publication transaction which turns a pending SQLite intent into an
acknowledged public event only after a Hypercore receipt is verified.
"""

from __future__ import annotations

import copy
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .events import validate_event
from .domain.conflicts import (
    LINEAGE_AGGREGATE_TYPE,
    LINEAGE_EVENT_TYPE,
    LINEAGE_PAYLOAD_KIND,
    LINEAGE_RECEIPT_SCHEMA,
)
from .storage import scan_public_payload
from .sync import (
    CATALOG_SCHEMA,
    PEER_BUNDLE_SCHEMA,
    SIDECAR_PROTOCOL,
    HypercoreSidecar,
    HypercoreUnavailable,
    PeerSyncError,
    select_catalog_entries,
)


AUTO_ADAPTER = object()

_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:-]{1,256}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
_FEED_TYPES = frozenset({"catalog", "bundle", "media", "lineage"})
_FEED_TYPE_MESSAGE = "feed_type must be catalog, bundle, media, or lineage"
_FEED_DECLARATION_SCHEMA = "hapa.language.hypercore-feed.v1"
_ACTIONS = frozenset(
    {
        "status",
        "doctor",
        "init",
        "catalog",
        "select",
        "append",
        "verify",
        "inspect",
        "push",
        "pull",
    }
)

_SAFE_SIDECAR_ERRORS = {
    "digest_mismatch": ("selected peer bytes failed their expected digest", 409),
    "duplicate_selection": ("a feed may be selected only once", 400),
    "event_identity_conflict": ("the event identity conflicts with feed history", 409),
    "event_identity_mismatch": ("selected peer bytes have another event identity", 409),
    "feed_conflict": ("the feed identity conflicts with existing state", 409),
    "feed_not_found": ("the requested feed is unavailable", 404),
    "invalid_event": ("the event failed public feed validation", 400),
    "invalid_event_chain": ("the event does not extend the origin feed", 409),
    "invalid_feed_id": ("feed_id is invalid", 400),
    "invalid_feed_type": ("feed_type is invalid", 400),
    "invalid_peer_declaration": ("the peer feed declaration is invalid", 409),
    "invalid_peer_event": ("peer bytes failed verification", 409),
    "invalid_port": ("peer port is invalid", 400),
    "invalid_selection": ("peer selection is invalid", 400),
    "loopback_required": ("peer transfer is restricted to loopback", 400),
    "privacy_denied": ("private data is denied at the public feed boundary", 400),
    "selection_required": ("at least one peer selection is required", 400),
}


class SyncRuntimeError(RuntimeError):
    """Stable, sanitized error safe for API and JSON CLI adapters."""

    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "status": self.status}


class PeerSyncRuntime:
    """One shared-core coordinator for Hypercore diagnostics and actions.

    Passing no ``adapter`` constructs the cheap, lazy ``HypercoreSidecar``
    client.  Passing ``None`` explicitly disables the optional runtime.  The
    constructor never invokes Node and never initializes a feed.
    """

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        storage: Optional[Any] = None,
        adapter: Any = AUTO_ADAPTER,
    ) -> None:
        self.state_root = Path(state_root).expanduser().absolute()
        self.storage = storage
        self.adapter = (
            HypercoreSidecar(self.state_root) if adapter is AUTO_ADAPTER else adapter
        )
        self._mutation_lock = threading.RLock()

    def dispatch(
        self, action: str, command: Optional[Mapping[str, Any]] = None
    ) -> Dict[str, Any]:
        if not isinstance(action, str) or action not in _ACTIONS:
            raise SyncRuntimeError(
                "unsupported_sync_action", "sync action is unsupported", 400
            )
        value = self._mapping(command or {}, "command")
        if action == "status":
            self._fields(value, optional={"event_id"})
            return self.status(event_id=value.get("event_id"))
        if action == "doctor":
            self._fields(value)
            return self.doctor()
        return getattr(self, action)(value)

    def plan(self, action: str, command: Mapping[str, Any]) -> Dict[str, Any]:
        """Validate a mutating command without invoking Node or changing state."""

        if action == "init":
            value = self._command(
                command,
                required={"feed_id", "feed_type"},
                optional={"metadata"},
            )
            feed_id = self._token(value["feed_id"], "feed_id")
            feed_type = value["feed_type"]
            if feed_type not in _FEED_TYPES:
                raise SyncRuntimeError(
                    "invalid_feed_type",
                    _FEED_TYPE_MESSAGE,
                    400,
                )
            metadata = self._mapping(value.get("metadata", {}), "metadata")
            summary = {
                "feed_id": feed_id,
                "feed_type": feed_type,
                "metadata_field_count": len(metadata),
            }
        elif action == "append":
            value = self._command(command, required={"feed_id", "event"})
            event = self._mapping(value["event"], "event")
            self._assert_public(event, "event")
            validation = validate_event(event, require_signature=False)
            if not validation.ok:
                raise SyncRuntimeError(
                    "invalid_event", "event failed structural validation", 400
                )
            feed_id = self._token(value["feed_id"], "feed_id")
            if event.get("feed_id") != feed_id:
                raise SyncRuntimeError(
                    "feed_identity_mismatch",
                    "feed_id does not match the signed event",
                    409,
                )
            summary = {
                "feed_id": feed_id,
                "feed_type": self._event_feed_type(event),
                "event_id": self._token(event.get("event_id"), "event.event_id"),
                "digest": self._hex_key(event.get("digest"), "event.digest"),
            }
        elif action in {"select", "pull"}:
            host, port, selections, max_blocks = self._transfer_request(command)
            summary = {
                "host": host,
                "port": port,
                "selection_count": len(selections),
                "block_count": sum(
                    0 if item.get("blocks") == "all" else len(item.get("blocks", []))
                    for item in selections
                ),
                "all_blocks_requested": any(
                    item.get("blocks") == "all" for item in selections
                ),
                "max_blocks": max_blocks,
            }
        elif action == "push":
            value = self._command(
                command,
                required={"event_id"},
                optional={"feed_id", "feed_type", "metadata"},
            )
            if self.storage is None:
                raise SyncRuntimeError(
                    "publication_storage_unavailable",
                    "publication storage is unavailable",
                    503,
                )
            event_id = self._token(value["event_id"], "event_id")
            try:
                publication = dict(self.storage.publication_state(event_id))
                events = self.storage.events("public")
            except Exception as exc:
                raise SyncRuntimeError(
                    "publication_storage_unavailable",
                    "publication storage is unavailable",
                    503,
                ) from exc
            if publication.get("state") == "local-only":
                raise SyncRuntimeError(
                    "publication_intent_required",
                    "a pending publication intent is required",
                    409,
                )
            event = next(
                (item for item in events if item.get("event_id") == event_id), None
            )
            if event is None:
                raise SyncRuntimeError(
                    "public_event_unavailable", "public event is unavailable", 404
                )
            self._assert_public(event, "event")
            feed_id = self._token(event.get("feed_id"), "event.feed_id")
            feed_type = self._event_feed_type(event)
            if "feed_id" in value and self._token(value["feed_id"], "feed_id") != feed_id:
                raise SyncRuntimeError(
                    "feed_identity_mismatch",
                    "feed_id does not match the stored public event",
                    409,
                )
            if "feed_type" in value and value["feed_type"] != feed_type:
                raise SyncRuntimeError(
                    "feed_type_mismatch",
                    "feed_type does not match the stored public event",
                    409,
                )
            self._mapping(value.get("metadata", {}), "metadata")
            summary = {
                "event_id": event_id,
                "feed_id": feed_id,
                "feed_type": feed_type,
                "current_state": publication.get("state"),
            }
        else:
            raise SyncRuntimeError(
                "unsupported_sync_action", "sync action cannot be planned", 400
            )
        return {
            "ok": True,
            "action": "sync.%s" % action,
            "dry_run": True,
            "status": "validated_not_applied",
            "truth_state": "no_feed_replica_or_custody_mutation",
            "plan": summary,
        }

    def doctor(self) -> Dict[str, Any]:
        """Report dependency truth without exposing paths or process stderr."""

        if self.adapter is None:
            return self._unavailable_doctor("hypercore_adapter_disabled")
        script_path = getattr(self.adapter, "script_path", None)
        if script_path is not None:
            try:
                if not Path(script_path).is_file():
                    return self._unavailable_doctor("hypercore_adapter_unavailable")
            except (OSError, TypeError, ValueError):
                return self._unavailable_doctor("hypercore_adapter_unavailable")
        try:
            raw = self.adapter.doctor()
        except Exception:
            return self._unavailable_doctor("hypercore_runtime_unavailable")
        if not isinstance(raw, Mapping):
            return self._degraded_doctor("hypercore_adapter_contract_mismatch")

        protocol = self._safe_text(raw.get("protocol"), fallback="unknown")
        node = raw.get("node") if isinstance(raw.get("node"), Mapping) else {}
        dependencies = (
            raw.get("dependencies")
            if isinstance(raw.get("dependencies"), Mapping)
            else {}
        )
        features = raw.get("features") if isinstance(raw.get("features"), Mapping) else {}
        safe_dependencies: Dict[str, Dict[str, Any]] = {}
        expected_versions = {"hypercore": "11.33.2", "hyperswarm": "4.17.0"}
        dependencies_match = True
        for name, expected in expected_versions.items():
            item = dependencies.get(name)
            item = item if isinstance(item, Mapping) else {}
            version = self._safe_text(item.get("version"), fallback="unknown")
            declared_expected = self._safe_text(item.get("expected"), fallback=expected)
            available = item.get("available") is True
            safe_dependencies[name] = {
                "version": version,
                "expected": declared_expected,
                "available": available,
            }
            dependencies_match = dependencies_match and (
                version == expected and declared_expected == expected and available
            )

        node_version = self._safe_text(node.get("version"), fallback="unknown")
        node_supported = node.get("supported") is True
        safe_features = {
            name: features.get(name) is True
            for name in (
                "actual_hypercore",
                "sparse_blocks",
                "catalog_and_bundle_cores",
                "loopback_serve",
                "autobase",
                "hyperbee",
            )
        }
        essential_features = all(
            safe_features[name]
            for name in (
                "actual_hypercore",
                "sparse_blocks",
                "catalog_and_bundle_cores",
                "loopback_serve",
            )
        )
        contract_ok = (
            raw.get("ok") is True
            and raw.get("available") is True
            and raw.get("status") == "available"
            and protocol == SIDECAR_PROTOCOL
            and node_supported
            and dependencies_match
            and essential_features
        )
        result: Dict[str, Any] = {
            "ok": True,
            "action": "sync.doctor",
            "protocol": SIDECAR_PROTOCOL,
            "available": contract_ok,
            "status": "available" if contract_ok else "degraded",
            "reason": None if contract_ok else "runtime_or_dependency_mismatch",
            "node": {"version": node_version, "supported": node_supported},
            "dependencies": safe_dependencies,
            "features": safe_features,
        }
        return result

    def status(self, *, event_id: Optional[Any] = None) -> Dict[str, Any]:
        """Separate current adapter availability from durable custody evidence."""

        if event_id is not None:
            event_id = self._token(event_id, "event_id")
        doctor = self.doctor()
        pending: List[Dict[str, Any]] = []
        publication: Optional[Dict[str, Any]] = None
        if self.storage is not None:
            try:
                if event_id is not None:
                    publication = dict(self.storage.publication_state(event_id))
                pending = [dict(item) for item in self.storage.pending_publications()]
            except Exception:
                return {
                    "ok": True,
                    "action": "sync.status",
                    "available": doctor["available"],
                    "status": "degraded",
                    "state": "unknown",
                    "reason": "publication_state_unavailable",
                    "acknowledged": False,
                    "pending_count": 0,
                    "doctor": doctor,
                }

        acknowledged = bool(publication and publication.get("acknowledged") is True)
        state = "idle"
        receipt: Optional[Dict[str, Any]] = None
        if publication is not None:
            state = str(publication.get("state") or "local-only")
            if acknowledged:
                receipt = self._stored_receipt(publication)
        elif pending:
            state = "local-unacknowledged"

        runtime_status = str(doctor["status"])
        if doctor["available"]:
            if acknowledged:
                status = "acknowledged"
            elif publication is not None and state == "local-unacknowledged":
                status = "pending"
            elif pending:
                status = "pending"
            else:
                status = "available"
        else:
            status = runtime_status
        result = {
            "ok": True,
            "action": "sync.status",
            "available": doctor["available"],
            "status": status,
            "runtime_status": runtime_status,
            "state": state,
            "acknowledged": acknowledged,
            "pending_count": len(pending),
            "doctor": doctor,
        }
        if doctor.get("reason"):
            result["reason"] = doctor["reason"]
        if receipt is not None:
            result["receipt"] = receipt
        return result

    def init(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        value = self._command(
            command, required={"feed_id", "feed_type"}, optional={"metadata"}
        )
        feed_id = self._token(value["feed_id"], "feed_id")
        feed_type = value["feed_type"]
        if feed_type not in _FEED_TYPES:
            raise SyncRuntimeError(
                "invalid_feed_type", _FEED_TYPE_MESSAGE, 400
            )
        metadata = self._mapping(value.get("metadata", {}), "metadata")
        with self._mutation_lock:
            self._require_available()
            raw = self._adapter_call(
                "init_feed", feed_id, feed_type=feed_type, metadata=metadata
            )
        result = self._init_result(raw, action="sync.init")
        if result["declaration"].get("metadata") != metadata:
            raise SyncRuntimeError(
                "feed_metadata_mismatch",
                "feed metadata conflicts with the existing declaration",
                409,
            )
        return result

    def inspect(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        value = self._feed_reference(command)
        self._require_available()
        raw = self._adapter_call("inspect", **value)
        return self._inspection_result(raw, action="sync.inspect")

    def verify(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        value = self._feed_reference(command)
        self._require_available()
        raw = self._adapter_call("verify", **value)
        return self._verification_result(raw, action="sync.verify")

    def append(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        value = self._command(command, required={"feed_id", "event"})
        feed_id = self._token(value["feed_id"], "feed_id")
        event = self._mapping(value["event"], "event")
        with self._mutation_lock:
            result = self._append_verified(feed_id, event)
        result["action"] = "sync.append"
        result["publication_state"] = "receipt_not_recorded_by_append_action"
        return result

    def catalog(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        """Inspect/filter a catalog and emit deterministic sparse selections.

        A caller-supplied catalog event is only a selection preview.  A catalog
        read from a local feed is first verified by the sidecar.  Neither path
        projects peer knowledge or changes publication custody.
        """

        value = self._command(
            command,
            optional={
                "catalog_event",
                "feed_id",
                "feed_key",
                "card_ids",
                "languages",
                "communities",
            },
        )
        supplied_event = value.get("catalog_event")
        references = [name for name in ("feed_id", "feed_key") if name in value]
        if (supplied_event is None) == (len(references) == 0):
            raise SyncRuntimeError(
                "invalid_request",
                "catalog requires catalog_event or exactly one feed reference",
                400,
            )
        if len(references) > 1:
            raise SyncRuntimeError(
                "invalid_request", "catalog accepts one feed reference", 400
            )

        trust_state = "unverified_selection_preview"
        source: Dict[str, Any]
        if supplied_event is not None:
            catalog_event = self._mapping(supplied_event, "catalog_event")
            source = {"kind": "supplied_event"}
        else:
            reference = self._feed_reference({references[0]: value[references[0]]})
            verification = self.verify(reference)
            if verification.get("status") != "verified":
                raise SyncRuntimeError(
                    "catalog_not_verified", "catalog feed is not fully verified", 409
                )
            inspection = self.inspect(reference)
            if inspection.get("feed_type") != "catalog":
                raise SyncRuntimeError(
                    "invalid_catalog_feed", "requested feed is not a catalog", 400
                )
            verified_blocks = set(verification.get("verified_blocks", []))
            candidates = [
                item
                for item in inspection.get("blocks", [])
                if isinstance(item, Mapping)
                and item.get("index") in verified_blocks
                and isinstance(item.get("value"), Mapping)
                and item["value"].get("payload", {}).get("kind") == "catalog"
            ]
            if not candidates:
                raise SyncRuntimeError(
                    "catalog_unavailable", "catalog feed has no verified event", 404
                )
            chosen = max(candidates, key=lambda item: int(item["index"]))
            catalog_event = dict(chosen["value"])
            trust_state = "cryptographically_verified_not_projected"
            source = {
                "kind": "verified_feed",
                "feed_key": inspection["feed_key"],
                "block_index": chosen["index"],
            }

        card_ids = self._string_list(value.get("card_ids", []), "card_ids")
        languages = self._string_list(value.get("languages", []), "languages")
        communities = self._string_list(value.get("communities", []), "communities")
        try:
            entries = select_catalog_entries(
                catalog_event,
                card_ids=card_ids,
                languages=languages,
                communities=communities,
            )
        except PeerSyncError as exc:
            raise SyncRuntimeError(
                "invalid_catalog", "catalog selection failed validation", 400
            ) from exc
        selections = self._selections_from_entries(entries)
        return {
            "ok": True,
            "action": "sync.catalog",
            "status": "selected",
            "truth_state": trust_state,
            "source": source,
            "entry_count": len(entries),
            "entries": entries,
            "selections": selections,
            "acknowledged": False,
        }

    def select(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        return self._transfer(command, action="sync.select")

    def pull(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        return self._transfer(command, action="sync.pull")

    def push(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        """Append one pending origin event and persist only a verified receipt."""

        value = self._command(
            command,
            required={"event_id"},
            optional={"feed_id", "feed_type", "metadata"},
        )
        if self.storage is None:
            raise SyncRuntimeError(
                "publication_storage_unavailable",
                "publication storage is unavailable",
                503,
            )
        event_id = self._token(value["event_id"], "event_id")
        with self._mutation_lock:
            try:
                publication = dict(self.storage.publication_state(event_id))
                events = self.storage.events("public")
            except Exception as exc:
                raise SyncRuntimeError(
                    "publication_storage_unavailable",
                    "publication storage is unavailable",
                    503,
                ) from exc
            if publication.get("state") == "local-only":
                raise SyncRuntimeError(
                    "publication_intent_required",
                    "a pending publication intent is required",
                    409,
                )
            event = next((item for item in events if item.get("event_id") == event_id), None)
            if event is None:
                raise SyncRuntimeError(
                    "public_event_unavailable", "public event is unavailable", 404
                )
            self._assert_public(event, "event")
            feed_id = self._token(event.get("feed_id"), "event.feed_id")
            if "feed_id" in value and self._token(value["feed_id"], "feed_id") != feed_id:
                raise SyncRuntimeError(
                    "feed_identity_mismatch",
                    "feed_id does not match the stored public event",
                    409,
                )
            feed_type = self._event_feed_type(event)
            if "feed_type" in value and value["feed_type"] != feed_type:
                raise SyncRuntimeError(
                    "feed_type_mismatch",
                    "feed_type does not match the stored public event",
                    409,
                )
            if publication.get("acknowledged") is True:
                return {
                    "ok": True,
                    "action": "sync.push",
                    "status": "acknowledged",
                    "state": "acknowledged",
                    "acknowledged": True,
                    "idempotent": True,
                    "receipt": self._stored_receipt(publication),
                    "receipt_source": "stored_immutable_receipt",
                }

            metadata = self._mapping(value.get("metadata", {}), "metadata")
            self._require_available()
            initialized = self._adapter_call(
                "init_feed", feed_id, feed_type=feed_type, metadata=metadata
            )
            init_result = self._init_result(initialized, action="sync.init")
            if init_result["declaration"].get("metadata") != metadata:
                raise SyncRuntimeError(
                    "feed_metadata_mismatch",
                    "feed metadata conflicts with the existing declaration",
                    409,
                )
            appended = self._append_verified(feed_id, event)
            receipt = appended["receipt"]
            if receipt["feed_key"] != init_result["feed_key"]:
                raise SyncRuntimeError(
                    "receipt_feed_mismatch",
                    "Hypercore receipt does not match the initialized feed",
                    409,
                )
            try:
                acknowledged = dict(
                    self.storage.acknowledge_publication(event_id, receipt)
                )
            except Exception as exc:
                raise SyncRuntimeError(
                    "publication_receipt_rejected",
                    "publication receipt could not be recorded",
                    409,
                ) from exc
            if acknowledged.get("acknowledged") is not True:
                raise SyncRuntimeError(
                    "publication_receipt_rejected",
                    "publication receipt could not be recorded",
                    409,
                )
            return {
                "ok": True,
                "action": "sync.push",
                "status": "acknowledged",
                "state": "acknowledged",
                "acknowledged": True,
                "idempotent": appended["idempotent"],
                "receipt": receipt,
                "receipt_source": "verified_hypercore_append",
            }

    def _transfer(self, command: Mapping[str, Any], *, action: str) -> Dict[str, Any]:
        host, port, normalized, max_blocks = self._transfer_request(command)
        with self._mutation_lock:
            self._require_available()
            raw = self._adapter_call(
                "sync_select",
                host=host,
                port=port,
                selections=normalized,
                max_blocks=max_blocks,
            )
        return self._transfer_result(raw, action=action, requested=normalized)

    def _transfer_request(
        self, command: Mapping[str, Any]
    ) -> Tuple[str, int, List[Dict[str, Any]], Optional[int]]:
        value = self._command(
            command,
            required={"host", "port", "selections"},
            optional={"max_blocks"},
        )
        host = value["host"]
        if host not in _LOOPBACK_HOSTS:
            raise SyncRuntimeError(
                "loopback_required", "peer transfer is restricted to loopback", 400
            )
        port = value["port"]
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise SyncRuntimeError("invalid_port", "peer port is invalid", 400)
        selections = value["selections"]
        if not isinstance(selections, Sequence) or isinstance(
            selections, (str, bytes, bytearray)
        ) or not selections:
            raise SyncRuntimeError(
                "selection_required", "at least one peer selection is required", 400
            )
        normalized = self._normalize_transfer_selections(selections)
        max_blocks = value.get("max_blocks")
        if max_blocks is not None and (
            not isinstance(max_blocks, int)
            or isinstance(max_blocks, bool)
            or max_blocks < 0
        ):
            raise SyncRuntimeError(
                "invalid_max_blocks", "max_blocks must be a non-negative integer", 400
            )
        return host, port, normalized, max_blocks

    def _append_verified(
        self, feed_id: str, event: Mapping[str, Any]
    ) -> Dict[str, Any]:
        self._assert_public(event, "event")
        self._require_available()
        raw = self._adapter_call("append", feed_id, event)
        if not isinstance(raw, Mapping):
            raise SyncRuntimeError(
                "invalid_append_receipt", "Hypercore append returned no valid receipt", 503
            )
        receipt = self._origin_receipt(raw.get("receipt"), event)
        verification_raw = self._adapter_call("verify", feed_id=feed_id)
        verification = self._verification_result(
            verification_raw, action="sync.verify"
        )
        if (
            verification.get("status") != "verified"
            or receipt["block_index"] not in verification.get("verified_blocks", [])
            or verification.get("feed_key") != receipt["feed_key"]
        ):
            raise SyncRuntimeError(
                "append_receipt_unverified",
                "Hypercore append receipt could not be verified",
                409,
            )
        return {
            "ok": True,
            "status": "acknowledged",
            "acknowledged": True,
            "idempotent": raw.get("idempotent") is True,
            "receipt": receipt,
            "verification": {
                "status": verification["status"],
                "feed_key": verification["feed_key"],
                "verified_blocks": verification["verified_blocks"],
            },
        }

    def _adapter_call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return getattr(self.adapter, method)(*args, **kwargs)
        except HypercoreUnavailable as exc:
            raise SyncRuntimeError(
                "peer_sync_unavailable", "peer sync adapter is unavailable", 503
            ) from exc
        except PeerSyncError as exc:
            prefix = str(exc).split(":", 1)[0]
            if prefix in _SAFE_SIDECAR_ERRORS:
                message, status = _SAFE_SIDECAR_ERRORS[prefix]
                raise SyncRuntimeError(prefix, message, status) from exc
            raise SyncRuntimeError(
                "peer_sync_rejected", "peer sync operation was rejected", 409
            ) from exc
        except SyncRuntimeError:
            raise
        except Exception as exc:
            raise SyncRuntimeError(
                "peer_sync_failed", "peer sync operation failed", 503
            ) from exc

    def _require_available(self) -> Dict[str, Any]:
        doctor = self.doctor()
        if doctor.get("available") is not True:
            code = (
                "peer_sync_degraded"
                if doctor.get("status") == "degraded"
                else "peer_sync_unavailable"
            )
            raise SyncRuntimeError(code, "peer sync adapter is unavailable", 503)
        return doctor

    @staticmethod
    def _mapping(value: Any, name: str) -> Dict[str, Any]:
        if not isinstance(value, Mapping):
            raise SyncRuntimeError(
                "invalid_request", "%s must be a JSON object" % name, 400
            )
        return copy.deepcopy(dict(value))

    @staticmethod
    def _fields(
        value: Mapping[str, Any],
        *,
        required: Iterable[str] = (),
        optional: Iterable[str] = (),
    ) -> None:
        required_set = set(required)
        allowed = required_set | set(optional)
        if set(value) - allowed:
            raise SyncRuntimeError(
                "invalid_request", "sync request contains unsupported fields", 400
            )
        if required_set - set(value):
            raise SyncRuntimeError(
                "invalid_request", "sync request is missing required fields", 400
            )

    def _command(
        self,
        command: Mapping[str, Any],
        *,
        required: Iterable[str] = (),
        optional: Iterable[str] = (),
    ) -> Dict[str, Any]:
        value = self._mapping(command, "command")
        self._fields(value, required=required, optional=optional)
        self._assert_public(value, "command")
        return value

    def _feed_reference(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        value = self._command(command, optional={"feed_id", "feed_key"})
        supplied = [name for name in ("feed_id", "feed_key") if name in value]
        if len(supplied) != 1:
            raise SyncRuntimeError(
                "invalid_request", "exactly one feed reference is required", 400
            )
        name = supplied[0]
        if name == "feed_key":
            return {name: self._hex_key(value[name], name)}
        return {name: self._token(value[name], name)}

    @staticmethod
    def _assert_public(value: Any, path: str) -> None:
        violations = scan_public_payload(value, path)
        if violations:
            raise SyncRuntimeError(
                "private_data_denied",
                "private learner data is denied at the peer sync boundary",
                400,
            )

    @staticmethod
    def _safe_text(value: Any, *, fallback: str) -> str:
        if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value):
            return value
        return fallback

    @staticmethod
    def _token(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value or len(value) > 512:
            raise SyncRuntimeError("invalid_request", "%s is invalid" % name, 400)
        if any(ord(character) < 0x20 for character in value):
            raise SyncRuntimeError("invalid_request", "%s is invalid" % name, 400)
        return value

    @staticmethod
    def _hex_key(value: Any, name: str) -> str:
        if not isinstance(value, str) or _HEX_64.fullmatch(value) is None:
            raise SyncRuntimeError("invalid_request", "%s is invalid" % name, 400)
        return value

    @classmethod
    def _string_list(cls, value: Any, name: str) -> List[str]:
        if not isinstance(value, list):
            raise SyncRuntimeError("invalid_request", "%s must be a list" % name, 400)
        result = [cls._token(item, name) for item in value]
        if len(result) != len(set(result)):
            raise SyncRuntimeError(
                "invalid_request", "%s must not contain duplicates" % name, 400
            )
        return sorted(result)

    @staticmethod
    def _unavailable_doctor(reason: str) -> Dict[str, Any]:
        return {
            "ok": True,
            "action": "sync.doctor",
            "protocol": SIDECAR_PROTOCOL,
            "available": False,
            "status": "unavailable",
            "reason": reason,
        }

    @staticmethod
    def _degraded_doctor(reason: str) -> Dict[str, Any]:
        return {
            "ok": True,
            "action": "sync.doctor",
            "protocol": SIDECAR_PROTOCOL,
            "available": False,
            "status": "degraded",
            "reason": reason,
        }

    def _init_result(self, raw: Any, *, action: str) -> Dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore feed initialization failed", 503
            )
        self._assert_public(raw, "response")
        feed_id = self._token(raw.get("feed_id"), "feed_id")
        feed_type = raw.get("feed_type")
        if feed_type not in _FEED_TYPES:
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore feed initialization failed", 503
            )
        feed_key = self._hex_key(raw.get("feed_key"), "feed_key")
        feed_length = raw.get("feed_length")
        if (
            not isinstance(feed_length, int)
            or isinstance(feed_length, bool)
            or feed_length < 1
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore feed initialization failed", 503
            )
        declaration = raw.get("declaration")
        if not isinstance(declaration, Mapping):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore feed initialization failed", 503
            )
        if (
            raw.get("ok") is not True
            or raw.get("status") != "ready"
            or declaration.get("schema_version") != _FEED_DECLARATION_SCHEMA
            or declaration.get("feed_id") != feed_id
            or declaration.get("feed_type") != feed_type
            or declaration.get("feed_key") != feed_key
            or (raw.get("idempotent") is not True and feed_length != 1)
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore feed initialization failed", 503
            )
        return {
            "ok": True,
            "action": action,
            "status": "ready",
            "idempotent": raw.get("idempotent") is True,
            "feed_id": feed_id,
            "feed_type": feed_type,
            "feed_key": feed_key,
            "feed_length": feed_length,
            "declaration": copy.deepcopy(dict(declaration)),
        }

    def _inspection_result(self, raw: Any, *, action: str) -> Dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore inspection failed", 503
            )
        self._assert_public(raw, "response")
        feed_length = raw.get("feed_length")
        contiguous_length = raw.get("contiguous_length")
        available = self._block_indexes(
            raw.get("available_blocks"), feed_length, "available_blocks"
        )
        missing = self._block_indexes(
            raw.get("missing_blocks"), feed_length, "missing_blocks"
        )
        blocks = raw.get("blocks")
        if not isinstance(blocks, list):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore inspection failed", 503
            )
        block_indexes = []
        for block in blocks:
            if not isinstance(block, Mapping) or set(block) != {"index", "value"}:
                raise SyncRuntimeError(
                    "invalid_sidecar_response", "Hypercore inspection failed", 503
                )
            block_indexes.append(block.get("index"))
        expected = list(range(feed_length))
        if (
            raw.get("ok") is not True
            or raw.get("status") not in {"complete", "partial"}
            or not isinstance(contiguous_length, int)
            or isinstance(contiguous_length, bool)
            or not 0 <= contiguous_length <= feed_length
            or set(available).intersection(missing)
            or sorted(available + missing) != expected
            or block_indexes != available
            or (raw.get("status") == "complete") != (not missing)
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore inspection failed", 503
            )
        result = {
            "ok": raw.get("ok") is True,
            "action": action,
            "status": raw.get("status"),
            "feed_id": self._token(raw.get("feed_id"), "feed_id"),
            "feed_type": raw.get("feed_type"),
            "feed_key": self._hex_key(raw.get("feed_key"), "feed_key"),
            "role": raw.get("role"),
            "feed_length": feed_length,
            "contiguous_length": contiguous_length,
            "available_blocks": available,
            "missing_blocks": missing,
            "blocks": copy.deepcopy(blocks),
        }
        if result["feed_type"] not in _FEED_TYPES:
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore inspection failed", 503
            )
        return result

    def _verification_result(self, raw: Any, *, action: str) -> Dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore verification failed", 503
            )
        self._assert_public(raw, "response")
        feed_length = raw.get("feed_length")
        verified = self._block_indexes(
            raw.get("verified_blocks"), feed_length, "verified_blocks"
        )
        missing = self._block_indexes(
            raw.get("missing_blocks"), feed_length, "missing_blocks"
        )
        unverified = self._block_indexes(
            raw.get("unverified_blocks"), feed_length, "unverified_blocks"
        )
        errors = self._safe_verification_errors(raw.get("errors", []))
        status = raw.get("status")
        covered = verified + missing + unverified
        if (
            status not in {"verified", "partial", "quarantined"}
            or len(covered) != len(set(covered))
            or any(index not in covered for index in range(feed_length))
            or (status == "verified")
            != (
                raw.get("ok") is True
                and verified == list(range(feed_length))
                and not missing
                and not unverified
                and not errors
            )
            or (status == "partial" and (errors or (not missing and not unverified)))
            or (status == "quarantined" and not errors)
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore verification failed", 503
            )
        return {
            "ok": raw.get("ok") is True,
            "action": action,
            "status": status,
            "feed_id": self._token(raw.get("feed_id"), "feed_id"),
            "feed_key": self._hex_key(raw.get("feed_key"), "feed_key"),
            "feed_length": feed_length,
            "verified_blocks": verified,
            "missing_blocks": missing,
            "unverified_blocks": unverified,
            "errors": errors,
        }

    @staticmethod
    def _block_indexes(value: Any, feed_length: Any, name: str) -> List[int]:
        if (
            not isinstance(feed_length, int)
            or isinstance(feed_length, bool)
            or feed_length < 1
            or not isinstance(value, list)
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore block state is invalid", 503
            )
        if any(
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
            or index >= feed_length
            for index in value
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore block state is invalid", 503
            )
        if value != sorted(set(value)):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "Hypercore block state is invalid", 503
            )
        return list(value)

    @classmethod
    def _safe_verification_errors(cls, value: Any) -> List[Dict[str, Any]]:
        if not isinstance(value, list):
            return [{"errors": ["verification_failed"]}]
        result = []
        for raw in value:
            if not isinstance(raw, Mapping):
                result.append({"errors": ["verification_failed"]})
                continue
            item: Dict[str, Any] = {}
            if isinstance(raw.get("block_index"), int):
                item["block_index"] = raw["block_index"]
            if isinstance(raw.get("event_id"), str) and len(raw["event_id"]) <= 512:
                item["event_id"] = raw["event_id"]
            errors = raw.get("errors")
            if isinstance(errors, list):
                item["errors"] = [
                    error
                    if isinstance(error, str) and _SAFE_TOKEN.fullmatch(error)
                    else "verification_failed"
                    for error in errors
                ]
            else:
                item["errors"] = ["verification_failed"]
            result.append(item)
        return result

    def _origin_receipt(
        self, raw: Any, event: Mapping[str, Any]
    ) -> Dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise SyncRuntimeError(
                "invalid_append_receipt", "Hypercore append returned no valid receipt", 503
            )
        receipt = {
            "feed_key": self._hex_key(raw.get("feed_key"), "receipt.feed_key"),
            "block_index": raw.get("block_index"),
            "feed_length": raw.get("feed_length"),
            "event_id": raw.get("event_id"),
            "digest": raw.get("digest"),
        }
        block = receipt["block_index"]
        length = receipt["feed_length"]
        if (
            not isinstance(block, int)
            or isinstance(block, bool)
            or block < 1
            or not isinstance(length, int)
            or isinstance(length, bool)
            or length != block + 1
            or receipt["event_id"] != event.get("event_id")
            or receipt["digest"] != event.get("digest")
        ):
            raise SyncRuntimeError(
                "invalid_append_receipt", "Hypercore append returned no valid receipt", 503
            )
        return receipt

    def _stored_receipt(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        raw = {
            "feed_key": state.get("feed_key"),
            "block_index": state.get("block_index"),
            "feed_length": state.get("feed_length"),
            "event_id": state.get("event_id"),
            "digest": state.get("event_digest"),
        }
        return {
            "feed_key": self._hex_key(raw["feed_key"], "receipt.feed_key"),
            "block_index": raw["block_index"],
            "feed_length": raw["feed_length"],
            "event_id": raw["event_id"],
            "digest": raw["digest"],
        }

    @staticmethod
    def _event_feed_type(event: Mapping[str, Any]) -> str:
        payload = event.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        contract = (
            event.get("event_type"),
            event.get("aggregate_type"),
            payload.get("kind"),
            payload.get("schema_version"),
        )
        contracts = {
            (
                "peer.catalog.published",
                "peer_catalog",
                "catalog",
                CATALOG_SCHEMA,
            ): "catalog",
            (
                "peer.card_bundle.published",
                "card_bundle",
                "card_bundle",
                PEER_BUNDLE_SCHEMA,
            ): "bundle",
            (
                "peer.media.published",
                "media",
                "media",
                "hapa.language.peer-media.v1",
            ): "media",
            (
                LINEAGE_EVENT_TYPE,
                LINEAGE_AGGREGATE_TYPE,
                LINEAGE_PAYLOAD_KIND,
                LINEAGE_RECEIPT_SCHEMA,
            ): "lineage",
        }
        if contract not in contracts:
            raise SyncRuntimeError(
                "unsupported_public_feed_event",
                "stored event is not supported by a public feed contract",
                400,
            )
        return contracts[contract]

    @classmethod
    def _selections_from_entries(
        cls, entries: Sequence[Mapping[str, Any]]
    ) -> List[Dict[str, Any]]:
        grouped: Dict[str, Dict[int, Dict[str, Any]]] = {}
        for raw in entries:
            feed_key = cls._hex_key(raw.get("feed_key"), "entry.feed_key")
            index = raw.get("block_index")
            if not isinstance(index, int) or isinstance(index, bool) or index < 1:
                raise SyncRuntimeError(
                    "invalid_catalog", "catalog entry has an invalid block", 400
                )
            block = {
                "index": index,
                "event_id": raw.get("event_id"),
                "digest": raw.get("digest"),
            }
            existing = grouped.setdefault(feed_key, {}).get(index)
            if existing is not None and existing != block:
                raise SyncRuntimeError(
                    "catalog_position_conflict",
                    "catalog contains conflicting feed positions",
                    409,
                )
            grouped[feed_key][index] = block
        return [
            {
                "feed_key": feed_key,
                "blocks": [grouped[feed_key][index] for index in sorted(grouped[feed_key])],
            }
            for feed_key in sorted(grouped)
        ]

    def _transfer_result(
        self,
        raw: Any,
        *,
        action: str,
        requested: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        """Validate and minimize the untrusted sidecar transfer response."""

        invalid = SyncRuntimeError(
            "invalid_sidecar_response", "peer transfer returned an invalid result", 503
        )
        if not isinstance(raw, Mapping):
            raise invalid
        self._assert_public(raw, "response")
        selections = raw.get("selections")
        local_feed_keys = raw.get("local_feed_keys")
        if (
            raw.get("ok") is not True
            or raw.get("status") not in {"complete", "partial"}
            or raw.get("sparse") is not True
            or not isinstance(raw.get("resumed"), bool)
            or not isinstance(selections, list)
            or not isinstance(local_feed_keys, list)
        ):
            raise invalid

        if any(
            not isinstance(feed_key, str) or _HEX_64.fullmatch(feed_key) is None
            for feed_key in local_feed_keys
        ) or local_feed_keys != sorted(set(local_feed_keys)):
            raise invalid

        expected_by_key = {item["feed_key"]: item.get("blocks", []) for item in requested}
        expected_keys = sorted(expected_by_key)
        if len(expected_by_key) != len(requested) or len(selections) != len(requested):
            raise invalid

        selection_fields = {
            "feed_key",
            "feed_id",
            "feed_type",
            "feed_length",
            "status",
            "requested_blocks",
            "downloaded_blocks",
            "already_present_blocks",
            "remaining_blocks",
            "unverified_blocks",
            "missing_ancestry",
            "missing_media",
            "receipts",
        }
        transfer_receipts: List[Dict[str, Any]] = []
        safe_selections: List[Dict[str, Any]] = []
        seen_keys: List[str] = []
        resumed = False
        any_partial = False
        for raw_item in selections:
            if not isinstance(raw_item, Mapping) or set(raw_item) != selection_fields:
                raise invalid
            item = dict(raw_item)
            feed_key = item.get("feed_key")
            feed_id = item.get("feed_id")
            feed_type = item.get("feed_type")
            feed_length = item.get("feed_length")
            if (
                not isinstance(feed_key, str)
                or _HEX_64.fullmatch(feed_key) is None
                or feed_key not in expected_by_key
                or not isinstance(feed_id, str)
                or not feed_id
                or len(feed_id) > 512
                or any(ord(character) < 0x20 for character in feed_id)
                or feed_type not in _FEED_TYPES
                or not isinstance(feed_length, int)
                or isinstance(feed_length, bool)
                or feed_length < 1
                or item.get("status") not in {"complete", "partial"}
            ):
                raise invalid
            seen_keys.append(feed_key)

            try:
                requested_blocks = self._block_indexes(
                    item.get("requested_blocks"), feed_length, "requested_blocks"
                )
                downloaded = self._block_indexes(
                    item.get("downloaded_blocks"), feed_length, "downloaded_blocks"
                )
                already_present = self._block_indexes(
                    item.get("already_present_blocks"),
                    feed_length,
                    "already_present_blocks",
                )
                remaining = self._block_indexes(
                    item.get("remaining_blocks"), feed_length, "remaining_blocks"
                )
                unverified = self._block_indexes(
                    item.get("unverified_blocks"), feed_length, "unverified_blocks"
                )
            except SyncRuntimeError as exc:
                raise invalid from exc

            requested_spec = expected_by_key[feed_key]
            if requested_spec == "all":
                expected_blocks = list(range(feed_length))
            else:
                expected_blocks = sorted(
                    {
                        0,
                        *(
                            block if isinstance(block, int) else block["index"]
                            for block in requested_spec
                        ),
                    }
                )
            transfer_partition = downloaded + already_present + remaining
            if (
                requested_blocks != expected_blocks
                or len(transfer_partition) != len(set(transfer_partition))
                or sorted(transfer_partition) != requested_blocks
                or 0 in unverified
                or not set(unverified).issubset(set(requested_blocks) - set(remaining))
            ):
                raise invalid

            raw_ancestry = item.get("missing_ancestry")
            if not isinstance(raw_ancestry, Mapping) or set(raw_ancestry) != {
                str(index) for index in unverified
            }:
                raise invalid
            missing_ancestry: Dict[str, List[int]] = {}
            for index in unverified:
                missing = raw_ancestry.get(str(index))
                if (
                    not isinstance(missing, list)
                    or any(
                        not isinstance(ancestor, int)
                        or isinstance(ancestor, bool)
                        or ancestor < 1
                        or ancestor >= index
                        for ancestor in missing
                    )
                    or missing != sorted(set(missing))
                    or not missing
                ):
                    raise invalid
                missing_ancestry[str(index)] = list(missing)

            missing_media = item.get("missing_media")
            if (
                not isinstance(missing_media, list)
                or any(
                    not isinstance(digest, str) or _HEX_64.fullmatch(digest) is None
                    for digest in missing_media
                )
                or missing_media != sorted(set(missing_media))
            ):
                raise invalid

            raw_receipts = item.get("receipts")
            if not isinstance(raw_receipts, list):
                raise invalid
            receipts = [self._transfer_receipt(receipt) for receipt in raw_receipts]
            if receipts != sorted(receipts, key=lambda receipt: receipt["block_index"]):
                raise invalid
            receipt_blocks = [receipt["block_index"] for receipt in receipts]
            expected_receipt_blocks = sorted(
                set(requested_blocks) - {0} - set(remaining) - set(unverified)
            )
            if (
                len(receipt_blocks) != len(set(receipt_blocks))
                or receipt_blocks != expected_receipt_blocks
                or any(
                    receipt["feed_key"] != feed_key
                    or receipt["feed_length"] != feed_length
                    for receipt in receipts
                )
            ):
                raise invalid

            partial = bool(remaining or unverified or missing_media)
            if (item["status"] == "partial") != partial:
                raise invalid
            resumed = resumed or any(index > 0 for index in already_present)
            any_partial = any_partial or partial
            transfer_receipts.extend(receipts)
            safe_selections.append(
                {
                    "feed_key": feed_key,
                    "feed_id": feed_id,
                    "feed_type": feed_type,
                    "feed_length": feed_length,
                    "status": item["status"],
                    "requested_blocks": requested_blocks,
                    "downloaded_blocks": downloaded,
                    "already_present_blocks": already_present,
                    "remaining_blocks": remaining,
                    "unverified_blocks": unverified,
                    "missing_ancestry": missing_ancestry,
                    "missing_media": list(missing_media),
                    "receipts": receipts,
                }
            )

        if (
            seen_keys != expected_keys
            or not set(expected_keys).issubset(local_feed_keys)
            or (raw["status"] == "partial") != any_partial
            or raw["resumed"] != resumed
        ):
            raise invalid
        transfer_receipts.sort(
            key=lambda item: (item["feed_key"], item["block_index"], item["event_id"])
        )
        return {
            "ok": True,
            "action": action,
            "status": raw["status"],
            "sparse": True,
            "resumed": resumed,
            "selections": safe_selections,
            "local_feed_keys": list(local_feed_keys),
            "transfer_receipts": transfer_receipts,
            "acknowledged": False,
            "publication_state": "unchanged",
            "truth_state": "peer_transfer_not_origin_publication",
        }

    def _normalize_transfer_selections(
        self, selections: Sequence[Any]
    ) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        seen_feeds = set()
        for raw in selections:
            item = self._mapping(raw, "selection")
            self._fields(item, required={"feed_key"}, optional={"blocks"})
            feed_key = self._hex_key(item["feed_key"], "selection.feed_key")
            if feed_key in seen_feeds:
                raise SyncRuntimeError(
                    "duplicate_selection", "a feed may be selected only once", 400
                )
            seen_feeds.add(feed_key)
            blocks = item.get("blocks", [])
            if blocks == "all":
                normalized.append({"feed_key": feed_key, "blocks": "all"})
                continue
            if not isinstance(blocks, list):
                raise SyncRuntimeError(
                    "invalid_selection", "selection blocks must be a list or all", 400
                )
            normalized_blocks: List[Union[int, Dict[str, Any]]] = []
            seen_blocks: Dict[int, Union[int, Dict[str, Any]]] = {}
            for raw_block in blocks:
                if isinstance(raw_block, int) and not isinstance(raw_block, bool):
                    index = raw_block
                    block: Union[int, Dict[str, Any]] = index
                else:
                    block_value = self._mapping(raw_block, "selection block")
                    self._fields(
                        block_value,
                        required={"index"},
                        optional={"event_id", "digest"},
                    )
                    index = block_value["index"]
                    block = {"index": index}
                    if "event_id" in block_value:
                        block["event_id"] = self._token(
                            block_value["event_id"], "selection block event_id"
                        )
                    if "digest" in block_value:
                        block["digest"] = self._hex_key(
                            block_value["digest"], "selection block digest"
                        )
                if (
                    not isinstance(index, int)
                    or isinstance(index, bool)
                    or index < 0
                ):
                    raise SyncRuntimeError(
                        "invalid_selection", "selection block index is invalid", 400
                    )
                existing = seen_blocks.get(index)
                if existing is not None and existing != block:
                    raise SyncRuntimeError(
                        "invalid_selection",
                        "selection contains conflicting block expectations",
                        400,
                    )
                if existing is None:
                    seen_blocks[index] = block
                    normalized_blocks.append(block)
            normalized_blocks.sort(
                key=lambda value: value if isinstance(value, int) else value["index"]
            )
            normalized.append({"feed_key": feed_key, "blocks": normalized_blocks})
        normalized.sort(key=lambda item: item["feed_key"])
        return normalized

    def _transfer_receipt(self, raw: Any) -> Dict[str, Any]:
        fields = {"feed_key", "block_index", "feed_length", "event_id", "digest"}
        if not isinstance(raw, Mapping) or set(raw) != fields:
            raise SyncRuntimeError(
                "invalid_sidecar_response", "peer transfer receipt is invalid", 503
            )
        feed_key = raw.get("feed_key")
        block = raw.get("block_index")
        length = raw.get("feed_length")
        event_id = raw.get("event_id")
        digest = raw.get("digest")
        if (
            not isinstance(feed_key, str)
            or _HEX_64.fullmatch(feed_key) is None
            or not isinstance(block, int)
            or isinstance(block, bool)
            or block < 1
            or not isinstance(length, int)
            or isinstance(length, bool)
            or length <= block
            or not isinstance(event_id, str)
            or not event_id
            or len(event_id) > 512
            or any(ord(character) < 0x20 for character in event_id)
            or not isinstance(digest, str)
            or _HEX_64.fullmatch(digest) is None
        ):
            raise SyncRuntimeError(
                "invalid_sidecar_response", "peer transfer receipt is invalid", 503
            )
        return {
            "feed_key": feed_key,
            "block_index": block,
            "feed_length": length,
            "event_id": event_id,
            "digest": digest,
        }


__all__ = [
    "AUTO_ADAPTER",
    "PeerSyncRuntime",
    "SyncRuntimeError",
]
