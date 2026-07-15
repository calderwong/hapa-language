"""Canonical, hash-chained Hapa Language event envelopes.

This module deliberately has no knowledge of Cards, lessons, or learner domain
objects.  It supplies the small integrity contract shared by every aggregate:
canonical JSON, stable event identity, per-feed ancestry, and optional Ed25519
signatures supplied by the app-local Node sidecar.

Signatures establish custody of bytes.  They do not establish linguistic truth,
community authority, or teaching effectiveness.
"""

import base64
import hashlib
import json
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .constants import SCHEMA_VERSION, project_root


GENESIS_DIGEST = "0" * 64
EVENT_ID_PREFIX = "urn:hapa:language:event:"
PUBLIC_PRIVACY_CLASSES = frozenset(
    {"public_knowledge", "public_contribution", "aggregate_research"}
)
PRIVATE_PRIVACY_CLASSES = frozenset(
    {"private_learner", "private_media", "private_note", "local_private"}
)
ALL_PRIVACY_CLASSES = PUBLIC_PRIVACY_CLASSES | PRIVATE_PRIVACY_CLASSES
EXPORT_CLASSES = frozenset(
    {"never", "private_backup", "public_feed", "consented_aggregate"}
)


class EventError(ValueError):
    """Raised when an event cannot be constructed or validated."""


class IdentitySidecarError(RuntimeError):
    """Raised when the Ed25519 sidecar is unavailable or rejects a command."""


@dataclass(frozen=True)
class ValidationResult:
    """A structured validation result suitable for quarantine receipts."""

    ok: bool
    errors: Tuple[str, ...]
    digest: Optional[str]

    def require(self) -> None:
        if not self.ok:
            raise EventError("; ".join(self.errors))


def canonical_json(value: Any) -> str:
    """Return the canonical JSON representation used by the integrity ledger.

    The format is intentionally small and deterministic rather than a claim of
    full RFC 8785 support.  Schemas reject NaN/Infinity before this boundary.
    """

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def sha256_hex(value: Union[str, bytes]) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def utc_now() -> str:
    """Return a stable millisecond UTC timestamp."""

    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def new_event_id() -> str:
    return EVENT_ID_PREFIX + str(uuid.uuid4())


def payload_digest(payload: Any) -> str:
    return sha256_hex(canonical_json(payload))


def unsigned_envelope(event: Mapping[str, Any]) -> Dict[str, Any]:
    """Return exactly the fields covered by ``digest`` and the signature.

    Signature processing metadata is intentionally excluded; the key identity
    and all semantic/custody fields remain covered.  Unknown top-level fields are
    covered too, preserving forward-compatible extensions without making them
    invisible to integrity checks.
    """

    return {
        key: value
        for key, value in event.items()
        if key not in {"digest", "signature", "signature_status"}
    }


def event_digest(event: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(unsigned_envelope(event)))


def _call_signer(signer: Any, message: bytes) -> str:
    result = signer.sign(message) if hasattr(signer, "sign") else signer(message)
    if isinstance(result, Mapping):
        signature = result.get("signature")
    else:
        signature = result
    if not isinstance(signature, str) or not signature:
        raise EventError("signer did not return a signature")
    return signature


def _signer_key_id(signer: Any) -> Optional[str]:
    if hasattr(signer, "identity"):
        identity = signer.identity()
        if isinstance(identity, Mapping):
            value = identity.get("key_id")
            return value if isinstance(value, str) else None
    value = getattr(signer, "key_id", None)
    return value if isinstance(value, str) else None


def create_event(
    *,
    event_type: str,
    aggregate_id: str,
    aggregate_type: str,
    aggregate_version: int,
    feed_id: str,
    feed_sequence: int,
    previous_digest: Optional[str],
    actor_id: str,
    payload: Mapping[str, Any],
    privacy_class: str,
    export_class: str,
    event_id: Optional[str] = None,
    occurred_at: Optional[str] = None,
    correlation_id: Optional[str] = None,
    causation_id: Optional[str] = None,
    actor_pseudonym: Optional[str] = None,
    schema_version: str = SCHEMA_VERSION,
    key_id: Optional[str] = None,
    signer: Optional[Any] = None,
    extensions: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a canonical event envelope.

    Public events fail closed unless a signer and key identity are supplied.
    Private events remain usable while Node is unavailable and are explicitly
    labelled ``unsigned_local``; their digest chain still detects alteration.
    """

    if privacy_class not in ALL_PRIVACY_CLASSES:
        raise EventError("unsupported privacy_class: %s" % privacy_class)
    if export_class not in EXPORT_CLASSES:
        raise EventError("unsupported export_class: %s" % export_class)
    if aggregate_version < 1:
        raise EventError("aggregate_version must be >= 1")
    if feed_sequence < 0:
        raise EventError("feed_sequence must be >= 0")
    if feed_sequence == 0 and previous_digest not in {None, "", GENESIS_DIGEST}:
        raise EventError("a genesis event cannot name a non-genesis parent")
    if feed_sequence > 0 and not previous_digest:
        raise EventError("a non-genesis event requires previous_digest")
    if not all(
        isinstance(value, str) and value.strip()
        for value in (event_type, aggregate_id, aggregate_type, feed_id, actor_id)
    ):
        raise EventError("event identity fields must be non-empty strings")
    if not isinstance(payload, Mapping):
        raise EventError("payload must be an object")

    if signer is not None and key_id is None:
        key_id = _signer_key_id(signer)
    if privacy_class in PUBLIC_PRIVACY_CLASSES and (signer is None or not key_id):
        raise EventError("public events require an available signing identity")

    envelope: Dict[str, Any] = {
        "event_id": event_id or new_event_id(),
        "event_type": event_type,
        "aggregate_id": aggregate_id,
        "aggregate_type": aggregate_type,
        "aggregate_version": aggregate_version,
        "feed_id": feed_id,
        "feed_sequence": feed_sequence,
        "previous_digest": previous_digest or GENESIS_DIGEST,
        "payload_digest": payload_digest(payload),
        "actor_id": actor_id,
        "actor_pseudonym": actor_pseudonym,
        "correlation_id": correlation_id,
        "causation_id": causation_id,
        "privacy_class": privacy_class,
        "export_class": export_class,
        "occurred_at": occurred_at or utc_now(),
        "schema_version": schema_version,
        "key_id": key_id,
        "payload": dict(payload),
        "extensions": dict(extensions or {}),
    }
    envelope["digest"] = event_digest(envelope)
    if signer is None:
        envelope["signature"] = None
        envelope["signature_status"] = "unsigned_local"
    else:
        envelope["signature"] = _call_signer(
            signer, envelope["digest"].encode("ascii")
        )
        envelope["signature_status"] = "signed_unverified"
    return envelope


def _invoke_verifier(
    verifier: Any, message: bytes, signature: str, key_id: str
) -> bool:
    if hasattr(verifier, "verify"):
        result = verifier.verify(message, signature, key_id=key_id)
    else:
        result = verifier(message, signature, key_id)
    if isinstance(result, Mapping):
        return bool(result.get("valid"))
    return bool(result)


def validate_event(
    event: Mapping[str, Any],
    *,
    expected_previous_digest: Optional[str] = None,
    expected_sequence: Optional[int] = None,
    verifier: Optional[Any] = None,
    require_signature: Optional[bool] = None,
) -> ValidationResult:
    """Validate envelope structure, content digest, chain position, and signature."""

    errors: List[str] = []
    required = {
        "event_id",
        "event_type",
        "aggregate_id",
        "aggregate_type",
        "aggregate_version",
        "feed_id",
        "feed_sequence",
        "previous_digest",
        "payload_digest",
        "actor_id",
        "privacy_class",
        "export_class",
        "occurred_at",
        "schema_version",
        "key_id",
        "payload",
        "digest",
        "signature",
        "signature_status",
    }
    missing = sorted(required.difference(event.keys()))
    if missing:
        errors.append("missing_fields:" + ",".join(missing))

    privacy_class = event.get("privacy_class")
    export_class = event.get("export_class")
    if privacy_class not in ALL_PRIVACY_CLASSES:
        errors.append("invalid_privacy_class")
    if export_class not in EXPORT_CLASSES:
        errors.append("invalid_export_class")
    if privacy_class in PRIVATE_PRIVACY_CLASSES and export_class not in {
        "never",
        "private_backup",
    }:
        errors.append("private_event_exportable")
    if privacy_class == "aggregate_research" and export_class != "consented_aggregate":
        errors.append("aggregate_export_class_mismatch")
    if privacy_class in {"public_knowledge", "public_contribution"} and export_class != "public_feed":
        errors.append("public_export_class_mismatch")

    payload = event.get("payload")
    if not isinstance(payload, Mapping):
        errors.append("payload_not_object")
    else:
        try:
            if event.get("payload_digest") != payload_digest(payload):
                errors.append("payload_digest_mismatch")
        except (TypeError, ValueError):
            errors.append("payload_not_canonicalizable")

    actual_digest: Optional[str] = None
    try:
        actual_digest = event_digest(event)
        if event.get("digest") != actual_digest:
            errors.append("event_digest_mismatch")
    except (TypeError, ValueError):
        errors.append("event_not_canonicalizable")

    sequence = event.get("feed_sequence")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        errors.append("invalid_feed_sequence")
    if expected_sequence is not None and sequence != expected_sequence:
        errors.append("unexpected_feed_sequence")
    if expected_previous_digest is not None and event.get(
        "previous_digest"
    ) != expected_previous_digest:
        errors.append("previous_digest_mismatch")
    if sequence == 0 and event.get("previous_digest") != GENESIS_DIGEST:
        errors.append("invalid_genesis_parent")

    public_event = privacy_class in PUBLIC_PRIVACY_CLASSES
    signature_required = public_event if require_signature is None else require_signature
    signature = event.get("signature")
    key_id = event.get("key_id")
    if signature_required and (
        not isinstance(signature, str)
        or not signature
        or not isinstance(key_id, str)
        or not key_id
    ):
        errors.append("signature_required")
    elif signature:
        if verifier is None:
            if signature_required:
                errors.append("signature_verifier_unavailable")
        elif actual_digest is not None:
            try:
                if not _invoke_verifier(
                    verifier, actual_digest.encode("ascii"), signature, str(key_id)
                ):
                    errors.append("signature_invalid")
            except Exception:
                errors.append("signature_verification_failed")

    return ValidationResult(not errors, tuple(errors), actual_digest)


def require_valid_event(event: Mapping[str, Any], **kwargs: Any) -> None:
    validate_event(event, **kwargs).require()


class IdentitySidecar:
    """Small synchronous client for ``sidecar/identity.mjs``.

    Each call uses a short-lived JSON-lines process.  This keeps the boundary
    deterministic and avoids making identity availability depend on a daemon.
    The private key never crosses stdout.
    """

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        script_path: Optional[Union[str, Path]] = None,
        node_binary: Optional[str] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.state_root = Path(state_root).expanduser().resolve()
        self.script_path = Path(
            script_path or (project_root() / "sidecar" / "identity.mjs")
        ).resolve()
        self.node_binary = node_binary or shutil.which("node") or "node"
        self.timeout_seconds = timeout_seconds
        self._identity: Optional[Dict[str, Any]] = None

    def _command(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        if not self.script_path.is_file():
            raise IdentitySidecarError("identity sidecar is unavailable")
        request = dict(command)
        try:
            completed = subprocess.run(
                [
                    self.node_binary,
                    str(self.script_path),
                    "--state-root",
                    str(self.state_root),
                ],
                input=canonical_json(request) + "\n",
                text=True,
                capture_output=True,
                check=False,
                timeout=self.timeout_seconds,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise IdentitySidecarError("identity sidecar failed: %s" % exc) from exc
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        if completed.returncode != 0 or len(lines) != 1:
            detail = completed.stderr.strip() or "invalid sidecar response"
            raise IdentitySidecarError(detail)
        try:
            response = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise IdentitySidecarError("invalid JSON from identity sidecar") from exc
        if not response.get("ok"):
            error = response.get("error") or {}
            raise IdentitySidecarError(
                str(error.get("code") or "identity_error")
                + ": "
                + str(error.get("message") or "identity command failed")
            )
        return response

    def identity(self) -> Dict[str, Any]:
        if self._identity is None:
            response = self._command({"command": "init"})
            self._identity = {
                key: response[key]
                for key in ("algorithm", "node_id", "key_id", "public_key")
            }
        return dict(self._identity)

    @property
    def key_id(self) -> str:
        return str(self.identity()["key_id"])

    def sign(self, message: bytes) -> str:
        response = self._command(
            {
                "command": "sign",
                "message_base64": base64.b64encode(message).decode("ascii"),
            }
        )
        if response.get("key_id") != self.key_id:
            raise IdentitySidecarError("signing identity changed unexpectedly")
        return str(response["signature"])

    def verify(
        self,
        message: bytes,
        signature: str,
        *,
        key_id: Optional[str] = None,
        public_key: Optional[str] = None,
    ) -> bool:
        if key_id is not None and public_key is None and key_id != self.key_id:
            return False
        command: Dict[str, Any] = {
            "command": "verify",
            "message_base64": base64.b64encode(message).decode("ascii"),
            "signature": signature,
        }
        if public_key is not None:
            command["public_key"] = public_key
        response = self._command(command)
        if key_id is not None and response.get("key_id") != key_id:
            return False
        return bool(response.get("valid"))


def ordered_chain(events: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Return a chain in sequence order after rejecting gaps/duplicates."""

    result = sorted(events, key=lambda item: int(item.get("feed_sequence", -1)))
    for expected, event in enumerate(result):
        if event.get("feed_sequence") != expected:
            raise EventError("feed sequence is not contiguous")
    return result

