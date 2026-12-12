"""Explicit one-shot delivery of Hapa Language Card events to Overwind.

This module is deliberately separate from the offline Card Plane outbox.  A
successful call proves only that a loopback Overwind response has the exact
durable receipt shape and event bindings expected by the local Card Plane.  It
does not import those receipts, mutate local acknowledgement state, or grant
Overwind custody of the source Cards.

The caller must supply both the loopback endpoint and bearer token explicitly.
The token is used only in the ``Authorization`` header; it is never placed in a
URL, result, exception message, or log message.  Delivery is attempted exactly
once.  In particular, an ambiguous transport failure, malformed success reply,
or HTTP 207 partial result is never retried automatically.
"""

from __future__ import annotations

import copy
import http.client
import json
import math
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from .card_plane import ORIGIN_NODE, digest, validate_card_event
from .card_plane_outbox import CardPlaneOutbox, CardPlaneOutboxError
from .events import canonical_json


BATCH_PATH = "/v1/cards/events/batch"
BATCH_RESPONSE_SCHEMA = "hapa.card.ingress-batch-response.v1"
DELIVERY_RESULT_SCHEMA = "hapa.language.overwind-card-delivery.v1"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_BATCH_EVENTS = 500

_BATCH_RESPONSE_FIELDS = {
    "ok",
    "schema",
    "outcome",
    "input_count",
    "accepted_count",
    "failed_count",
    "outcome_counts",
    "results",
}


class OverwindCardDeliveryError(RuntimeError):
    """A safe, closed delivery failure without request or credential content."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        request_sent: bool,
        outcome_ambiguous: bool,
        http_status: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.request_sent = request_sent
        self.outcome_ambiguous = outcome_ambiguous
        self.http_status = http_status
        # The adapter never retries.  This flag lets a higher layer preserve
        # that rule after any request which may have reached Overwind.
        self.automatic_retry_safe = not request_sent and not outcome_ambiguous


@dataclass(frozen=True)
class TransportResponse:
    """Minimal response surface returned by an injected batch transport."""

    status_code: int
    content_type: Optional[str]
    body: bytes


CardBatchTransport = Callable[
    [str, str, Mapping[str, str], bytes, float], TransportResponse
]


def _configuration_error(message: str, code: str) -> OverwindCardDeliveryError:
    return OverwindCardDeliveryError(
        message,
        code=code,
        request_sent=False,
        outcome_ambiguous=False,
    )


def _submitted_error(
    message: str,
    code: str,
    *,
    ambiguous: bool,
    http_status: Optional[int] = None,
) -> OverwindCardDeliveryError:
    return OverwindCardDeliveryError(
        message,
        code=code,
        request_sent=True,
        outcome_ambiguous=ambiguous,
        http_status=http_status,
    )


def _normalize_loopback_origin(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise _configuration_error(
            "Overwind endpoint must be an explicit loopback HTTP origin",
            "invalid_endpoint",
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise _configuration_error(
            "Overwind endpoint must be an explicit loopback HTTP origin",
            "invalid_endpoint",
        ) from None
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1"}
        or port is None
        or port < 1
        or port > 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise _configuration_error(
            "Overwind endpoint must be an explicit loopback HTTP origin",
            "invalid_endpoint",
        )
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return "http://%s:%d" % (host, port)


def _validate_token(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or any(ord(character) < 33 or ord(character) > 126 for character in value)
    ):
        raise _configuration_error(
            "Overwind bearer token is invalid",
            "invalid_token",
        )
    return value


def _validate_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _configuration_error(
            "Overwind timeout must be a finite number between 0 and 60 seconds",
            "invalid_timeout",
        )
    timeout = float(value)
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 60:
        raise _configuration_error(
            "Overwind timeout must be a finite number between 0 and 60 seconds",
            "invalid_timeout",
        )
    return timeout


def _default_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout_seconds: float,
) -> TransportResponse:
    """Perform one direct HTTP request without proxying or redirect handling."""

    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(
        parsed.hostname,
        parsed.port,
        timeout=timeout_seconds,
    )
    try:
        # Low-level request construction avoids an implicit Accept-Encoding
        # application header.  Host and Content-Length remain required HTTP
        # framing; the three supplied Hapa ingress headers remain exact.
        connection.putrequest(method, parsed.path, skip_accept_encoding=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.putheader("Content-Length", str(len(body)))
        connection.endheaders(body)
        response = connection.getresponse()
        content_types = response.headers.get_all("Content-Type", [])
        content_type = content_types[0] if len(content_types) == 1 else None
        response_body = response.read(MAX_RESPONSE_BYTES + 1)
        return TransportResponse(
            status_code=response.status,
            content_type=content_type,
            body=response_body,
        )
    finally:
        connection.close()


def _reject_duplicate_members(pairs: Sequence[Any]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, member in pairs:
        if key in value:
            raise ValueError("duplicate JSON member")
        value[key] = member
    return value


def _reject_nonfinite(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _decode_response(response: TransportResponse) -> Mapping[str, Any]:
    if (
        not isinstance(response.status_code, int)
        or isinstance(response.status_code, bool)
        or response.status_code < 100
        or response.status_code > 599
        or not isinstance(response.body, bytes)
    ):
        raise _submitted_error(
            "Overwind returned an invalid transport response; do not automatically retry",
            "invalid_transport_response",
            ambiguous=True,
        )
    if response.status_code == 207:
        raise _submitted_error(
            "Overwind reported a partial batch; do not automatically retry",
            "partial_delivery",
            ambiguous=True,
            http_status=207,
        )
    if response.status_code != 200:
        ambiguous = response.status_code >= 500 or 200 <= response.status_code < 300
        raise _submitted_error(
            "Overwind rejected the Card batch",
            "http_rejected" if not ambiguous else "ambiguous_http_response",
            ambiguous=ambiguous,
            http_status=response.status_code,
        )
    if not isinstance(response.content_type, str) or (
        response.content_type.split(";", 1)[0].strip().lower() != "application/json"
    ):
        raise _submitted_error(
            "Overwind returned an invalid success content type; do not automatically retry",
            "invalid_success_content_type",
            ambiguous=True,
            http_status=200,
        )
    if not response.body or len(response.body) > MAX_RESPONSE_BYTES:
        raise _submitted_error(
            "Overwind returned an invalid success body; do not automatically retry",
            "invalid_success_body",
            ambiguous=True,
            http_status=200,
        )
    try:
        decoded = response.body.decode("utf-8", errors="strict")
        value = json.loads(
            decoded,
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, ValueError, TypeError):
        raise _submitted_error(
            "Overwind returned malformed JSON after submission; do not automatically retry",
            "malformed_success_response",
            ambiguous=True,
            http_status=200,
        ) from None
    if not isinstance(value, Mapping):
        raise _submitted_error(
            "Overwind returned an invalid success object; do not automatically retry",
            "invalid_success_response",
            ambiguous=True,
            http_status=200,
        )
    return value


def _positive_exact_count(value: Any, expected: int) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value == expected
    )


def _validate_batch_response(
    value: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
) -> Sequence[Dict[str, Any]]:
    count = len(events)
    results = value.get("results")
    if (
        set(value) != _BATCH_RESPONSE_FIELDS
        or value.get("ok") is not True
        or value.get("schema") != BATCH_RESPONSE_SCHEMA
        or value.get("outcome") != "accepted"
        or not _positive_exact_count(value.get("input_count"), count)
        or not _positive_exact_count(value.get("accepted_count"), count)
        or not _positive_exact_count(value.get("failed_count"), 0)
        or not isinstance(results, list)
        or len(results) != count
    ):
        raise _submitted_error(
            "Overwind success summary is not the exact batch contract; do not automatically retry",
            "invalid_batch_summary",
            ambiguous=True,
            http_status=200,
        )

    validated: list[Dict[str, Any]] = []
    for receipt, event in zip(results, events):
        if not isinstance(receipt, Mapping):
            raise _submitted_error(
                "Overwind returned an invalid durable receipt; do not automatically retry",
                "invalid_receipt",
                ambiguous=True,
                http_status=200,
            )
        expected_event = {
            "event_id": event["event_id"],
            "card_id": event["card_id"],
            "revision": event["revision"]["resulting"],
            "event_digest": event["digests"]["event"],
            "origin_sequence": event["origin"]["sequence"],
        }
        try:
            # Reuse the outbox's exact accepted/duplicate receipt closure.  The
            # mapping contains precisely the columns that validator binds.
            checked = CardPlaneOutbox._validate_receipt(receipt, expected_event)
        except (CardPlaneOutboxError, TypeError, ValueError, KeyError):
            raise _submitted_error(
                "Overwind returned an invalid durable receipt; do not automatically retry",
                "invalid_receipt",
                ambiguous=True,
                http_status=200,
            ) from None
        validated.append(checked)

    outcomes = Counter(receipt["outcome"] for receipt in validated)
    outcome_counts = value.get("outcome_counts")
    if (
        not isinstance(outcome_counts, Mapping)
        or set(outcome_counts) != set(outcomes)
        or any(
            not _positive_exact_count(outcome_counts.get(outcome), expected)
            for outcome, expected in outcomes.items()
        )
    ):
        raise _submitted_error(
            "Overwind receipt counts do not close the batch; do not automatically retry",
            "invalid_outcome_counts",
            ambiguous=True,
            http_status=200,
        )
    if (
        len({receipt["event_id"] for receipt in validated}) != count
        or len({receipt["receipt_id"] for receipt in validated}) != count
        or len({receipt["ledger_position"] for receipt in validated}) != count
    ):
        raise _submitted_error(
            "Overwind receipts do not form a unique batch closure; do not automatically retry",
            "non_unique_receipts",
            ambiguous=True,
            http_status=200,
        )
    return validated


class OverwindCardClient:
    """One-shot loopback delivery client for validated Universal Card events."""

    def __init__(
        self,
        *,
        endpoint: str,
        token: str,
        transport: Optional[CardBatchTransport] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._endpoint = _normalize_loopback_origin(endpoint)
        self._token = _validate_token(token)
        self._transport = transport if transport is not None else _default_transport
        if not callable(self._transport):
            raise _configuration_error(
                "Overwind transport must be callable",
                "invalid_transport",
            )
        self._timeout_seconds = _validate_timeout(timeout_seconds)

    def deliver_batch(
        self,
        events: Sequence[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        """Submit one batch once and return validated, unimported receipts."""

        if (
            not isinstance(events, Sequence)
            or isinstance(events, (str, bytes, bytearray))
            or not events
            or len(events) > MAX_BATCH_EVENTS
        ):
            raise _configuration_error(
                "Overwind Card delivery requires a bounded non-empty event sequence",
                "invalid_events",
            )
        normalized: list[Dict[str, Any]] = []
        try:
            for event in events:
                candidate = copy.deepcopy(event)
                normalized.append(copy.deepcopy(validate_card_event(candidate)))
        except Exception:
            raise _configuration_error(
                "Overwind Card delivery failed local event validation",
                "invalid_event",
            ) from None

        event_ids = [event["event_id"] for event in normalized]
        origin_sequences = [event["origin"]["sequence"] for event in normalized]
        if len(set(event_ids)) != len(event_ids) or len(set(origin_sequences)) != len(
            origin_sequences
        ):
            raise _configuration_error(
                "Overwind Card delivery requires unique event identities and origin sequences",
                "duplicate_event",
            )

        request_object = {"events": normalized}
        try:
            request_body = canonical_json(request_object).encode("utf-8")
            request_digest = digest(request_object)
        except (TypeError, ValueError):
            raise _configuration_error(
                "Overwind Card delivery failed local event serialization",
                "invalid_event",
            ) from None
        if len(request_body) > MAX_REQUEST_BYTES:
            raise _configuration_error(
                "Overwind Card delivery request exceeds its byte bound",
                "request_too_large",
            )
        request_headers = {
            "Authorization": "Bearer " + self._token,
            "Content-Type": "application/json",
            "X-Hapa-Origin-Node": ORIGIN_NODE,
        }
        try:
            response = self._transport(
                "POST",
                self._endpoint + BATCH_PATH,
                request_headers,
                request_body,
                self._timeout_seconds,
            )
        except Exception:
            raise _submitted_error(
                "Overwind delivery outcome is ambiguous; do not automatically retry",
                "ambiguous_transport_failure",
                ambiguous=True,
            ) from None
        if not isinstance(response, TransportResponse):
            raise _submitted_error(
                "Overwind returned an invalid transport response; do not automatically retry",
                "invalid_transport_response",
                ambiguous=True,
            )

        decoded = _decode_response(response)
        receipts = list(_validate_batch_response(decoded, normalized))
        outcome_counts = dict(sorted(Counter(row["outcome"] for row in receipts).items()))
        return {
            "schema": DELIVERY_RESULT_SCHEMA,
            "ok": True,
            "status": "durable_receipts_validated_not_imported",
            "origin_node": ORIGIN_NODE,
            "input_count": len(normalized),
            "outcome_counts": outcome_counts,
            "request_digest": request_digest,
            "receipts": receipts,
            "local_outbox_mutation": False,
            "acknowledgement_import_required": True,
            "receipt_authenticity": "not_cryptographically_verified",
        }


__all__ = [
    "BATCH_PATH",
    "BATCH_RESPONSE_SCHEMA",
    "DELIVERY_RESULT_SCHEMA",
    "MAX_BATCH_EVENTS",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "CardBatchTransport",
    "OverwindCardClient",
    "OverwindCardDeliveryError",
    "TransportResponse",
]
