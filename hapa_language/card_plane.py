"""Deterministic, offline Universal Hapa Card-plane contracts.

Hapa Language remains the native author and source of record.  This module
builds portable Universal Card envelopes and immutable events for validation
and operator-mediated delivery; it deliberately contains no network, process,
Anvil-store, or Overwind-store client.
"""

from __future__ import annotations

import base64
import copy
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .constants import NODE_ID
from .events import canonical_json, sha256_hex


ENVELOPE_SCHEMA = "hapa.card.envelope.v1"
EVENT_SCHEMA = "hapa.card.event.v1"
EXPORT_SCHEMA = "hapa.language.card-plane-export.v1"
STATUS_SCHEMA = "hapa.language.card-plane-status.v1"
ANVIL_REPORT_SCHEMA = "hapa.language.anvil-validation-report.v1"
ORIGIN_NODE = NODE_ID
DELIVERY_TRUTH_STATES = frozenset(
    {"local_unacknowledged", "local_stale", "acknowledged"}
)
COMMITTED_CANDIDATE_CODES = tuple("C%02d" % index for index in range(1, 11))
COMMITTED_SOURCE_DIGESTS = {
    "C01": "sha256:641ad93f91f440c7c06ebb8c51da5385982c06f49843cdd4adeb927d6418ef8d",
    "C02": "sha256:ae6cd8a70f79f7d948ab1fa6b547cfafdf80bdb122e9c1f937a4bda0774bc565",
    "C03": "sha256:8a877c9588c6b9a64e4ab95d7715feeedc8da6b88e663e90dfa0e81ac572ac98",
    "C04": "sha256:a293903befe307f19004e4505a99e77bab94bb289013a590c4aa4219e5263ad1",
    "C05": "sha256:8b8733d6c1625b58c50244cd817d5f7ec1852ae57b4ba3a59e524e7723cb17d0",
    "C06": "sha256:f1324e6db6d1a8bc57526d106c17c4e3cf6d28f4b3f5d278f696e3b00abb7930",
    "C07": "sha256:40c2a3b6eb36e3f04b7c5c838be78e173d3dc159e00079e2cf0d9d9adadc5264",
    "C08": "sha256:ff0dda83f4a5cf57fe8c56a0a009789b3b1cd495fe01b106b5f1f2d89ba5f84e",
    "C09": "sha256:2373b59a33173cbf8c0d80dfa03f93d3664112bd34847125985663e6fa53f870",
    "C10": "sha256:598845bfcf81fdb11201134c61078492606cb9584d644b5f03f3e7894e78fff5",
}
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_EVENT_ID = re.compile(
    r"^hapa-card-event:v1:[A-Za-z0-9_-]+:[0-9]{20}:[0-9a-f]{24}$"
)


class CardPlaneError(ValueError):
    """A stable local contract error; no external path or payload is exposed."""


def _mapping(value: Any, name: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise CardPlaneError("%s must be an object" % name)
    return copy.deepcopy(dict(value))


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CardPlaneError("%s must be a non-empty string" % name)
    return value.strip()


def _exact_fields(value: Mapping[str, Any], expected: Iterable[str], name: str) -> None:
    expected_fields = set(expected)
    actual = set(value)
    if actual != expected_fields:
        raise CardPlaneError(
            "%s fields differ: missing=%s unknown=%s"
            % (
                name,
                ",".join(sorted(expected_fields - actual)) or "none",
                ",".join(sorted(actual - expected_fields)) or "none",
            )
        )


def _b64(value: str) -> str:
    encoded = base64.urlsafe_b64encode(_text(value, "identity component").encode("utf-8"))
    return encoded.decode("ascii").rstrip("=")


def canonical_card_id(origin_node: str, origin_local_id: str) -> str:
    return "hapa-card:v1:%s:%s" % (_b64(origin_node), _b64(origin_local_id))


def canonical_native_alias(origin_node: str, origin_local_id: str) -> str:
    return "hapa-native:v1:%s:%s" % (_b64(origin_node), _b64(origin_local_id))


def digest(value: Any) -> str:
    return "sha256:" + sha256_hex(canonical_json(value))


def _timestamp(value: Any, name: str) -> str:
    text = _text(value, name)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text += "T00:00:00Z"
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CardPlaneError("%s must be an RFC3339 timestamp" % name) from exc
    return text


def _project_inspectable_dimensions(
    candidate_code: str,
    card: Mapping[str, Any],
    graph: Mapping[str, Any],
) -> Dict[str, Any]:
    """Rebuild the display-only six-lane projection from authoritative content."""

    raw_objects = graph.get("objects", [])
    if not isinstance(raw_objects, list):
        raise CardPlaneError("authoritative graph objects must be an array")
    objects = {
        str(item.get("identity", {}).get("global_id")): item
        for item in raw_objects
        if isinstance(item, Mapping)
        and isinstance(item.get("identity"), Mapping)
        and isinstance(item.get("identity", {}).get("global_id"), str)
    }
    refs = card.get("graph_refs", {})
    if not isinstance(refs, Mapping):
        raise CardPlaneError("authoritative card graph_refs must be an object")

    def committed_refs(
        roles: Tuple[str, ...], kinds: Tuple[str, ...]
    ) -> List[str]:
        candidates: List[str] = []
        for role in roles:
            values = refs.get(role, [])
            if not isinstance(values, list):
                raise CardPlaneError(
                    "authoritative card graph_refs.%s must be an array" % role
                )
            for value in values:
                if isinstance(value, str) and value not in candidates:
                    candidates.append(value)
        return [
            value
            for value in candidates
            if value in objects and objects[value].get("kind") in kinds
        ]

    def object_refs(kinds: Tuple[str, ...]) -> List[str]:
        return sorted(
            value
            for value, item in objects.items()
            if item.get("kind") in kinds
        )

    concept = committed_refs(
        ("focal", "contrast"),
        ("meaning_field", "concept_hypothesis", "contrast_set"),
    )
    sense = object_refs(("lexical_sense", "construal"))
    construction = committed_refs(("construction",), ("construction",))
    pronunciation = object_refs(("pronunciation", "prosody"))
    gesture = object_refs(
        ("embodied_form", "contextual_embodied_use", "recorded_performance")
    )
    residual = committed_refs(("residual",), ("semantic_residual",))
    availability = card.get("availability", {})
    if not isinstance(availability, Mapping):
        raise CardPlaneError("authoritative card availability must be an object")
    gaps = availability.get("gaps", {})
    if not isinstance(gaps, Mapping):
        raise CardPlaneError("authoritative card availability.gaps must be an object")
    media_gap = str(
        gaps.get(
            "licensed_audio_video",
            "missing: no licensed pronunciation media was returned",
        )
    )

    def lane(
        key: str,
        values: List[str],
        *,
        absent_status: str,
        absent_reason: str,
        absent_fixture: str = "no_committed_graph_object",
    ) -> Dict[str, Any]:
        available = bool(values)
        return {
            "key": key,
            "status": "available" if available else absent_status,
            "refs": copy.deepcopy(values),
            "reason": (
                "Exact committed candidate graph references are inspectable; "
                "this is not teaching acceptance."
                if available
                else absent_reason
            ),
            "truth_labels": {
                "fixture": (
                    "committed_candidate_graph_refs"
                    if available
                    else absent_fixture
                ),
                "runtime": "exact_ref_projection" if available else absent_status,
                "teaching": "candidate_not_accepted_for_teaching",
            },
        }

    dimensions = [
        lane(
            "concept",
            concept,
            absent_status="not_asserted",
            absent_reason="No distinct concept object is asserted by the committed fixture.",
        ),
        lane(
            "sense",
            sense,
            absent_status="not_asserted",
            absent_reason="No distinct sense or construal object is asserted by the committed fixture.",
        ),
        lane(
            "construction",
            construction,
            absent_status="not_asserted",
            absent_reason="No distinct construction object is asserted by the committed fixture.",
        ),
        lane(
            "pronunciation",
            pronunciation,
            absent_status="unavailable_missing_licensed_media",
            absent_reason=media_gap,
            absent_fixture="committed_availability_gap",
        ),
        lane(
            "gesture",
            gesture,
            absent_status="not_asserted",
            absent_reason="No embodied or gesture object is asserted by the committed fixture.",
        ),
        lane(
            "residual",
            residual,
            absent_status="not_asserted",
            absent_reason="No semantic residual object is asserted by the committed fixture.",
        ),
    ]
    return {
        "schema_version": "hapa.language.inspectable-card-dimensions.v1",
        "candidate_code": candidate_code,
        "dimension_order": [item["key"] for item in dimensions],
        "dimensions": dimensions,
        "truth_boundary": "runtime_projection_of_committed_candidate_fixture",
    }


def _authoritative_metadata(
    value: Any,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    authoritative = _mapping(value, "envelope.content.authoritative")
    _exact_fields(
        authoritative,
        {"schema_version", "candidate_code", "card", "graph", "claims", "sources"},
        "envelope.content.authoritative",
    )
    if authoritative["schema_version"] != "hapa.language.card-plane-authoritative.v1":
        raise CardPlaneError("unsupported authoritative Card content")
    code = _text(authoritative["candidate_code"], "authoritative candidate_code")
    if authoritative["candidate_code"] != code or code != code.upper():
        raise CardPlaneError("authoritative candidate code is not canonical")
    card = _mapping(authoritative["card"], "authoritative.card")
    graph = _mapping(authoritative["graph"], "authoritative.graph")
    _mapping(authoritative["claims"], "authoritative.claims")
    if not isinstance(authoritative["sources"], list):
        raise CardPlaneError("authoritative sources must be an array")
    identity = _mapping(card.get("identity"), "authoritative.card.identity")
    native_id = _text(
        identity.get("native_id"), "authoritative.card.identity.native_id"
    )
    legacy_global_id = _text(
        identity.get("global_id"), "authoritative.card.identity.global_id"
    )
    labels = card.get("labels")
    if not isinstance(labels, list) or not labels:
        raise CardPlaneError("authoritative.card.labels must be a non-empty array")
    title = next(
        (
            item.get("text").strip()
            for item in labels
            if isinstance(item, Mapping)
            and isinstance(item.get("text"), str)
            and item.get("text").strip()
        ),
        None,
    )
    if title is None:
        raise CardPlaneError("authoritative.card.labels must contain a text label")
    extensions = card.get("extensions", {})
    if not isinstance(extensions, Mapping):
        raise CardPlaneError("authoritative.card.extensions must be an object")
    provenance = extensions.get("hapa.language.provenance", {})
    if not isinstance(provenance, Mapping):
        provenance = {}
    source_at = _timestamp(
        provenance.get("created_at", "2026-07-14"),
        "authoritative card provenance created_at",
    )
    actor = _text(
        provenance.get("origin_actor", ORIGIN_NODE),
        "authoritative card provenance origin_actor",
    )
    languages = card.get("languages", [])
    if not isinstance(languages, list):
        raise CardPlaneError("authoritative.card.languages must be an array")
    availability = card.get("availability", {})
    if not isinstance(availability, Mapping):
        raise CardPlaneError("authoritative.card.availability must be an object")
    metadata = {
        "candidate_code": code,
        "native_id": native_id,
        "legacy_global_id": legacy_global_id,
        "title": title,
        "summary": _text(
            card.get("intended_outcome"), "authoritative.card.intended_outcome"
        ),
        "card_type": _text(card.get("card_type"), "authoritative.card.card_type"),
        "actor": actor,
        "source_at": source_at,
        "languages": copy.deepcopy(languages),
        "availability": copy.deepcopy(dict(availability)),
        "inspectable_dimensions": _project_inspectable_dimensions(code, card, graph),
    }
    return authoritative, metadata


def _record_parts(record: Mapping[str, Any]) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    row = _mapping(record, "record")
    expected = {
        "candidate_code",
        "card",
        "graph",
        "claims",
        "sources",
        "inspectable_dimensions",
    }
    _exact_fields(row, expected, "record")
    code = _text(row["candidate_code"], "candidate_code").upper()
    card = _mapping(row["card"], "card")
    authoritative = {
        "schema_version": "hapa.language.card-plane-authoritative.v1",
        "candidate_code": code,
        "card": card,
        "graph": _mapping(row["graph"], "graph"),
        "claims": _mapping(row["claims"], "claims"),
        "sources": copy.deepcopy(row["sources"]),
    }
    if not isinstance(authoritative["sources"], list):
        raise CardPlaneError("sources must be an array")
    authoritative, metadata = _authoritative_metadata(authoritative)
    supplied_dimensions = copy.deepcopy(row["inspectable_dimensions"])
    if canonical_json(supplied_dimensions) != canonical_json(
        metadata["inspectable_dimensions"]
    ):
        raise CardPlaneError(
            "record inspectable dimensions differ from authoritative projection"
        )
    return code, authoritative, metadata


def source_digest(record: Mapping[str, Any]) -> str:
    _code, authoritative, _metadata = _record_parts(record)
    return digest(authoritative)


def build_card_envelope(
    record: Mapping[str, Any],
    *,
    revision: int,
    previous_event_digest: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise CardPlaneError("revision must be a positive integer")
    code, authoritative, metadata = _record_parts(record)
    card_id = canonical_card_id(ORIGIN_NODE, metadata["native_id"])
    aliases = sorted(
        {
            canonical_native_alias(ORIGIN_NODE, metadata["native_id"]),
            metadata["legacy_global_id"],
            "hapa-language:candidate:%s" % code,
        }
    )
    envelope: Dict[str, Any] = {
        "schema": ENVELOPE_SCHEMA,
        "card_id": card_id,
        "identity": {
            "global_id": card_id,
            "origin_node": ORIGIN_NODE,
            "origin_local_id": metadata["native_id"],
            "aliases": aliases,
        },
        "card_type": "hapa_language_meaning_card",
        "title": metadata["title"],
        "summary": metadata["summary"],
        "owner": ORIGIN_NODE,
        "actor": metadata["actor"],
        "truth": {"state": "origin-authored", "record_owner": ORIGIN_NODE},
        "visibility": "node",
        "revision": {"number": revision, "event_id": None},
        "provenance": {
            "created_by_node": ORIGIN_NODE,
            "source_schema": authoritative["schema_version"],
            "source_ref": "hapa-language://cards/%s" % code,
        },
        "timestamps": {
            "origin_created_at": metadata["source_at"],
            "origin_updated_at": metadata["source_at"],
            # Universal envelope v1 requires a timestamp even before subscriber
            # delivery.  It records origin normalization, not durable delivery;
            # delivery truth is kept separately in the app-local wrapper.
            "acknowledged_at": metadata["source_at"],
        },
        "content": {
            "authoritative": authoritative,
            "digest": digest(authoritative),
        },
        "projections": {
            "candidate_code": code,
            "languages": copy.deepcopy(authoritative["card"].get("languages", [])),
            "meaning_card_type": metadata["card_type"],
            "availability": copy.deepcopy(authoritative["card"].get("availability", {})),
            "teaching_truth": "candidate_not_accepted_for_teaching",
        },
        "derived": {
            "inspectable_dimensions": metadata["inspectable_dimensions"],
            "authority": "derived_display_projection_not_origin_truth",
        },
    }
    if previous_event_digest is not None:
        if not _DIGEST.fullmatch(previous_event_digest):
            raise CardPlaneError("previous event digest is invalid")
        envelope["revision"]["previous_event_digest"] = previous_event_digest
    validate_card_envelope(envelope)
    return envelope


def validate_card_envelope(value: Any) -> Dict[str, Any]:
    envelope = _mapping(value, "envelope")
    _exact_fields(
        envelope,
        {
            "schema", "card_id", "identity", "card_type", "title", "summary",
            "owner", "actor", "truth", "visibility", "revision", "provenance",
            "timestamps", "content", "projections", "derived",
        },
        "envelope",
    )
    if envelope["schema"] != ENVELOPE_SCHEMA:
        raise CardPlaneError("unsupported Card envelope schema")
    identity = _mapping(envelope["identity"], "envelope.identity")
    _exact_fields(
        identity,
        {"global_id", "origin_node", "origin_local_id", "aliases"},
        "envelope.identity",
    )
    content = _mapping(envelope["content"], "envelope.content")
    _exact_fields(content, {"authoritative", "digest"}, "envelope.content")
    authoritative, metadata = _authoritative_metadata(content["authoritative"])
    if content["digest"] != digest(authoritative):
        raise CardPlaneError("Card authoritative content digest mismatch")
    card = _mapping(authoritative["card"], "authoritative.card")
    facets = card.get("validation_facets")
    if not isinstance(facets, list) or "candidate" not in facets:
        raise CardPlaneError("Card-plane export requires candidate truth")
    authority_facets = {
        "community_attested",
        "expert_reviewed",
        "accepted_for_teaching",
    }
    if any(facet in authority_facets for facet in facets):
        raise CardPlaneError(
            "Card-plane export cannot claim review or teaching authority"
        )

    expected_id = canonical_card_id(ORIGIN_NODE, metadata["native_id"])
    expected_identity = {
        "global_id": expected_id,
        "origin_node": ORIGIN_NODE,
        "origin_local_id": metadata["native_id"],
        "aliases": sorted(
            {
                canonical_native_alias(ORIGIN_NODE, metadata["native_id"]),
                metadata["legacy_global_id"],
                "hapa-language:candidate:%s" % metadata["candidate_code"],
            }
        ),
    }
    if (
        envelope["card_id"] != expected_id
        or canonical_json(identity) != canonical_json(expected_identity)
    ):
        raise CardPlaneError("Card identity is not the canonical origin-scoped ID")
    expected_scalars = {
        "card_type": "hapa_language_meaning_card",
        "title": metadata["title"],
        "summary": metadata["summary"],
        "owner": ORIGIN_NODE,
        "actor": metadata["actor"],
        "visibility": "node",
    }
    if any(envelope[field] != expected for field, expected in expected_scalars.items()):
        raise CardPlaneError(
            "Card envelope display metadata differs from authoritative content"
        )
    truth = _mapping(envelope["truth"], "envelope.truth")
    _exact_fields(
        truth,
        {"state", "record_owner"},
        "envelope.truth",
    )
    if canonical_json(truth) != canonical_json(
        {"state": "origin-authored", "record_owner": ORIGIN_NODE}
    ):
        raise CardPlaneError("Card envelope cannot claim subscriber or cultural authority")
    revision = _mapping(envelope["revision"], "envelope.revision")
    if set(revision) not in (
        {"number", "event_id"},
        {"number", "event_id", "previous_event_digest"},
    ):
        raise CardPlaneError("envelope.revision fields are invalid")
    if not isinstance(revision["number"], int) or isinstance(revision["number"], bool) or revision["number"] < 1:
        raise CardPlaneError("envelope revision must be positive")
    if revision["event_id"] is not None and not isinstance(revision["event_id"], str):
        raise CardPlaneError("envelope event identity must be a string or null")
    if "previous_event_digest" in revision and not _DIGEST.fullmatch(revision["previous_event_digest"]):
        raise CardPlaneError("envelope previous event digest is invalid")
    provenance = _mapping(envelope["provenance"], "envelope.provenance")
    _exact_fields(
        provenance,
        {"created_by_node", "source_schema", "source_ref"},
        "envelope.provenance",
    )
    expected_provenance = {
        "created_by_node": ORIGIN_NODE,
        "source_schema": authoritative["schema_version"],
        "source_ref": "hapa-language://cards/%s" % metadata["candidate_code"],
    }
    if canonical_json(provenance) != canonical_json(expected_provenance):
        raise CardPlaneError("Card provenance origin custody is invalid")
    timestamps = _mapping(envelope["timestamps"], "envelope.timestamps")
    _exact_fields(
        timestamps,
        {"origin_created_at", "origin_updated_at", "acknowledged_at"},
        "envelope.timestamps",
    )
    expected_timestamps = {
        "origin_created_at": metadata["source_at"],
        "origin_updated_at": metadata["source_at"],
        "acknowledged_at": metadata["source_at"],
    }
    if canonical_json(timestamps) != canonical_json(expected_timestamps):
        raise CardPlaneError(
            "Card envelope timestamps differ from authoritative provenance"
        )
    projections = _mapping(envelope["projections"], "envelope.projections")
    expected_projections = {
        "candidate_code": metadata["candidate_code"],
        "languages": metadata["languages"],
        "meaning_card_type": metadata["card_type"],
        "availability": metadata["availability"],
        "teaching_truth": "candidate_not_accepted_for_teaching",
    }
    if canonical_json(projections) != canonical_json(expected_projections):
        raise CardPlaneError(
            "Card envelope projections differ from authoritative content"
        )
    derived = _mapping(envelope["derived"], "envelope.derived")
    expected_derived = {
        "inspectable_dimensions": metadata["inspectable_dimensions"],
        "authority": "derived_display_projection_not_origin_truth",
    }
    if canonical_json(derived) != canonical_json(expected_derived):
        raise CardPlaneError(
            "Card envelope derived fields differ from authoritative content"
        )
    return envelope


def _event_digest(event: Mapping[str, Any]) -> str:
    packet = copy.deepcopy(dict(event))
    packet["digests"].pop("event", None)
    return digest(packet)


def _event_id(
    origin_sequence: int, card_id: str, event_type: str, payload_digest: str
) -> str:
    seed = canonical_json(
        [ORIGIN_NODE, origin_sequence, card_id, event_type, payload_digest]
    )
    return "hapa-card-event:v1:%s:%020d:%s" % (
        _b64(ORIGIN_NODE),
        origin_sequence,
        sha256_hex(seed)[:24],
    )


def build_card_event(
    record: Mapping[str, Any],
    *,
    origin_sequence: int,
    revision: int,
    previous_event_digest: Optional[str] = None,
    causation_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(origin_sequence, int) or isinstance(origin_sequence, bool) or origin_sequence < 1:
        raise CardPlaneError("origin sequence must be positive")
    event_type = "card.created" if revision == 1 else "card.revised"
    if event_type == "card.created" and (previous_event_digest is not None or causation_id is not None):
        raise CardPlaneError("a Card create cannot name predecessor history")
    if event_type == "card.revised" and (
        previous_event_digest is None or not isinstance(causation_id, str) or not causation_id
    ):
        raise CardPlaneError("a Card revision requires predecessor history")
    envelope = build_card_envelope(
        record, revision=revision, previous_event_digest=previous_event_digest
    )
    payload = {"card": envelope}
    payload_hash = digest(payload)
    _code, _authoritative, metadata = _record_parts(record)
    event: Dict[str, Any] = {
        "schema": EVENT_SCHEMA,
        "event_id": _event_id(origin_sequence, envelope["card_id"], event_type, payload_hash),
        "event_type": event_type,
        "card_id": envelope["card_id"],
        "origin": {"node": ORIGIN_NODE, "sequence": origin_sequence},
        "causality": {
            "correlation_id": "hapa-language-card-plane:%s:%d"
            % (envelope["identity"]["origin_local_id"], revision),
            "causation_id": causation_id,
            "lamport": origin_sequence,
        },
        "actor": {"id": envelope["actor"], "type": "service"},
        "revision": {"expected": revision - 1, "resulting": revision},
        "digests": {
            "previous_event": previous_event_digest,
            "content": payload_hash,
            "event": None,
        },
        "occurred_at": metadata["source_at"],
        "received_at": metadata["source_at"],
        "visibility": "node",
        "payload": payload,
    }
    event["digests"]["event"] = _event_digest(event)
    validate_card_event(event)
    return event


def validate_card_event(value: Any) -> Dict[str, Any]:
    event = _mapping(value, "event")
    _exact_fields(
        event,
        {
            "schema", "event_id", "event_type", "card_id", "origin", "causality",
            "actor", "revision", "digests", "occurred_at", "received_at",
            "visibility", "payload",
        },
        "event",
    )
    if event["schema"] != EVENT_SCHEMA or event["event_type"] not in {
        "card.created", "card.revised"
    }:
        raise CardPlaneError("unsupported Card event contract")
    if not isinstance(event["event_id"], str) or not _EVENT_ID.fullmatch(event["event_id"]):
        raise CardPlaneError("Card event identity is invalid")
    origin = _mapping(event["origin"], "event.origin")
    _exact_fields(origin, {"node", "sequence"}, "event.origin")
    if origin["node"] != ORIGIN_NODE:
        raise CardPlaneError("Card event origin custody is invalid")
    if not isinstance(origin["sequence"], int) or isinstance(origin["sequence"], bool) or origin["sequence"] < 1:
        raise CardPlaneError("Card event origin sequence is invalid")
    payload = _mapping(event["payload"], "event.payload")
    _exact_fields(payload, {"card"}, "event.payload")
    envelope = validate_card_envelope(payload["card"])
    if event["card_id"] != envelope["card_id"]:
        raise CardPlaneError("event and envelope Card identities differ")
    revision = _mapping(event["revision"], "event.revision")
    _exact_fields(revision, {"expected", "resulting"}, "event.revision")
    if any(
        not isinstance(revision[field], int) or isinstance(revision[field], bool)
        for field in ("expected", "resulting")
    ) or revision["expected"] < 0:
        raise CardPlaneError("Card event revision values are invalid")
    if revision.get("resulting") != revision.get("expected", -2) + 1:
        raise CardPlaneError("Card event revision must advance once")
    if revision["resulting"] != envelope["revision"]["number"]:
        raise CardPlaneError("event and envelope revisions differ")
    if (event["event_type"] == "card.created") != (revision["expected"] == 0):
        raise CardPlaneError("Card event type and revision differ")
    digests = _mapping(event["digests"], "event.digests")
    _exact_fields(
        digests,
        {"previous_event", "content", "event"},
        "event.digests",
    )
    if not isinstance(digests["content"], str) or not _DIGEST.fullmatch(
        digests["content"]
    ):
        raise CardPlaneError("Card event content digest is invalid")
    if not isinstance(digests["event"], str) or not _DIGEST.fullmatch(
        digests["event"]
    ):
        raise CardPlaneError("Card event digest is invalid")
    if digests.get("content") != digest(payload):
        raise CardPlaneError("Card event payload digest mismatch")
    expected_id = _event_id(
        origin["sequence"], event["card_id"], event["event_type"], digests["content"]
    )
    if event["event_id"] != expected_id or digests.get("event") != _event_digest(event):
        raise CardPlaneError("Card event identity or digest mismatch")
    causality = _mapping(event["causality"], "event.causality")
    _exact_fields(
        causality,
        {"correlation_id", "causation_id", "lamport"},
        "event.causality",
    )
    _text(causality["correlation_id"], "event.causality.correlation_id")
    expected_correlation_id = "hapa-language-card-plane:%s:%d" % (
        envelope["identity"]["origin_local_id"],
        revision["resulting"],
    )
    if causality["correlation_id"] != expected_correlation_id:
        raise CardPlaneError("Card event correlation identity is invalid")
    if causality["causation_id"] is not None and not isinstance(
        causality["causation_id"], str
    ):
        raise CardPlaneError("Card event causation identity is invalid")
    if causality.get("lamport") != origin["sequence"]:
        raise CardPlaneError("Card event Lamport clock is invalid")
    previous = digests.get("previous_event")
    envelope_previous = envelope["revision"].get("previous_event_digest")
    if envelope_previous != previous:
        raise CardPlaneError(
            "event and envelope predecessor digests differ"
        )
    if revision["expected"] == 0:
        if previous is not None or causality.get("causation_id") is not None:
            raise CardPlaneError("Card create cannot name predecessor history")
    elif not isinstance(previous, str) or not _DIGEST.fullmatch(previous) or not causality.get("causation_id"):
        raise CardPlaneError("Card revision requires predecessor history")
    actor = _mapping(event["actor"], "event.actor")
    _exact_fields(actor, {"id", "type"}, "event.actor")
    expected_actor = {"id": envelope["actor"], "type": "service"}
    if canonical_json(actor) != canonical_json(expected_actor):
        raise CardPlaneError("Card event actor differs from its envelope")
    if event["visibility"] != envelope["visibility"] or event["visibility"] != "node":
        raise CardPlaneError("Card event visibility differs from its envelope")
    expected_time = envelope["timestamps"]["origin_updated_at"]
    if (
        _timestamp(event["occurred_at"], "event.occurred_at") != expected_time
        or _timestamp(event["received_at"], "event.received_at") != expected_time
    ):
        raise CardPlaneError("Card event timestamps differ from authoritative provenance")
    return event


ANVIL_STANDARD: Mapping[str, Any] = {
    "id": "hapa-language-universal-meaning-card-v0.1",
    "name": "Hapa Language Universal Meaning Card",
    "version": "0.1.0",
    "description": "Validation-only structural gate; it grants no custody or teaching authority.",
    "requirements": [
        {"id": "identity", "kind": "meta", "path": "identity.global_id", "required": True, "min_len": 24},
        {"id": "origin", "kind": "meta", "path": "identity.origin_node", "required": True, "min_len": 1},
        {"id": "truth", "kind": "meta", "path": "truth.record_owner", "required": True, "min_len": 1},
        {"id": "content", "kind": "lore", "path": "content.authoritative", "required": True},
        {"id": "provenance", "kind": "meta", "path": "provenance.source_ref", "required": True, "min_len": 1},
        {"id": "aliases", "kind": "relationships", "path": "identity.aliases", "required": True, "min_items": 2},
    ],
}


def _path(value: Mapping[str, Any], dotted: str) -> Tuple[bool, Any]:
    current: Any = value
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


def build_anvil_validation_report(envelopes: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    for raw in envelopes:
        envelope = validate_card_envelope(raw)
        gaps: List[Dict[str, Any]] = []
        for requirement in ANVIL_STANDARD["requirements"]:
            present, found = _path(envelope, requirement["path"])
            missing = (
                not present
                or found is None
                or (isinstance(found, str) and not found.strip())
                or (isinstance(found, list) and not found)
            )
            if missing:
                gaps.append(
                    {"requirement_id": requirement["id"], "path": requirement["path"], "reason": "missing"}
                )
                continue
            if isinstance(requirement.get("min_len"), int) and isinstance(found, str) and len(found.strip()) < requirement["min_len"]:
                gaps.append(
                    {"requirement_id": requirement["id"], "path": requirement["path"], "reason": "too_short"}
                )
            if isinstance(requirement.get("min_items"), int) and isinstance(found, list) and len(found) < requirement["min_items"]:
                gaps.append(
                    {"requirement_id": requirement["id"], "path": requirement["path"], "reason": "too_few_items"}
                )
        results.append(
            {
                "card_id": envelope["card_id"],
                "input_digest": digest(envelope),
                "ok": not gaps,
                "gap_count": len(gaps),
                "gaps": gaps,
            }
        )
    report: Dict[str, Any] = {
        "schema_version": ANVIL_REPORT_SCHEMA,
        "mode": "validation_only",
        "source_owner": ORIGIN_NODE,
        "validator_contract": "hapa-anvil-node-required-path-v0.1",
        "standard": copy.deepcopy(dict(ANVIL_STANDARD)),
        "forge": False,
        "apply": False,
        "live_call": False,
        "source_unchanged": True,
        "count": len(results),
        "passing": sum(1 for item in results if item["ok"]),
        "results": results,
    }
    report["report_digest"] = digest(report)
    return report


def _package_candidate_code(value: Any, envelope: Mapping[str, Any]) -> str:
    candidate_code = _text(value, "package card candidate_code")
    projections = _mapping(envelope["projections"], "envelope.projections")
    projected_candidate_code = _text(
        projections.get("candidate_code"),
        "envelope.projections.candidate_code",
    )
    content = _mapping(envelope["content"], "envelope.content")
    authoritative = _mapping(
        content.get("authoritative"),
        "envelope.content.authoritative",
    )
    authoritative_candidate_code = _text(
        authoritative.get("candidate_code"),
        "envelope.content.authoritative.candidate_code",
    )
    if (
        value != candidate_code
        or projections.get("candidate_code") != projected_candidate_code
        or authoritative.get("candidate_code") != authoritative_candidate_code
        or candidate_code != projected_candidate_code
        or candidate_code != authoritative_candidate_code
    ):
        raise CardPlaneError(
            "package candidate code differs from envelope projection"
        )
    return candidate_code


def _closed_package_rows(value: Any) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise CardPlaneError("package cards must be a non-empty array")
    rows: List[Dict[str, Any]] = []
    candidate_codes: List[str] = []
    card_ids: List[str] = []
    event_ids: List[str] = []
    ordering: List[Tuple[str, str]] = []
    for raw in value:
        row = _mapping(raw, "package card")
        _exact_fields(
            row,
            {
                "candidate_code",
                "source_digest",
                "card_id",
                "envelope",
                "event",
                "member_digest",
            },
            "package card",
        )
        candidate_code = _text(
            row["candidate_code"], "package card candidate_code"
        )
        card_id = _text(row["card_id"], "package card card_id")
        raw_event = _mapping(row["event"], "package card event")
        event_id = _text(raw_event.get("event_id"), "package card event_id")
        candidate_codes.append(candidate_code)
        card_ids.append(card_id)
        event_ids.append(event_id)
        ordering.append((candidate_code, card_id))
        rows.append(row)
    if len(set(candidate_codes)) != len(candidate_codes):
        raise CardPlaneError("package candidate codes must be unique")
    if len(set(card_ids)) != len(card_ids):
        raise CardPlaneError("package Card identities must be unique")
    if len(set(event_ids)) != len(event_ids):
        raise CardPlaneError("package event identities must be unique")
    if ordering != sorted(ordering):
        raise CardPlaneError(
            "package cards are not in canonical candidate/Card order"
        )
    return rows


def _validate_committed_catalog(rows: Sequence[Mapping[str, Any]]) -> None:
    codes = tuple(row["candidate_code"] for row in rows)
    if codes != COMMITTED_CANDIDATE_CODES:
        raise CardPlaneError(
            "package does not cover the committed candidate catalog"
        )
    digests = {row["candidate_code"]: row["source_digest"] for row in rows}
    if digests != COMMITTED_SOURCE_DIGESTS:
        raise CardPlaneError(
            "package differs from the committed candidate source catalog"
        )


def build_export_package(
    planned: Sequence[Mapping[str, Any]],
    *,
    truth_state: str,
    expected_candidate_codes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    if truth_state not in DELIVERY_TRUTH_STATES:
        raise CardPlaneError("unsupported Card-plane delivery truth state")
    cards: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []
    for raw in planned:
        row = _mapping(raw, "planned Card")
        _exact_fields(row, {"candidate_code", "source_digest", "event"}, "planned Card")
        event = validate_card_event(row["event"])
        envelope = validate_card_envelope(event["payload"]["card"])
        candidate_code = _package_candidate_code(row["candidate_code"], envelope)
        if row["source_digest"] != envelope["content"]["digest"]:
            raise CardPlaneError("planned source and envelope digests differ")
        cards.append(
            {
                "candidate_code": candidate_code,
                "source_digest": row["source_digest"],
                "card_id": event["card_id"],
                "envelope": envelope,
                "event": event,
                "member_digest": digest({"envelope": envelope, "event": event}),
            }
        )
        events.append(copy.deepcopy(event))
    cards.sort(key=lambda item: (item["candidate_code"], item["card_id"]))
    events.sort(key=lambda item: (item["origin"]["sequence"], item["event_id"]))
    _closed_package_rows(cards)
    _validate_committed_catalog(cards)
    if expected_candidate_codes is not None:
        expected_codes = [
            _text(value, "expected candidate_code")
            for value in expected_candidate_codes
        ]
        if (
            len(set(expected_codes)) != len(expected_codes)
            or len(expected_codes) != len(cards)
            or set(expected_codes) != {item["candidate_code"] for item in cards}
        ):
            raise CardPlaneError(
                "package does not cover the committed candidate catalog"
            )
    anvil = build_anvil_validation_report([item["envelope"] for item in cards])
    package: Dict[str, Any] = {
        "schema_version": EXPORT_SCHEMA,
        "origin": {
            "node": ORIGIN_NODE,
            "custody": "native_authoring_retained",
            "content_truth": "candidate_not_accepted_for_teaching",
        },
        "truth_state": truth_state,
        "cards": cards,
        "anvil_validation": anvil,
        "overwind_handoff": {
            "mode": "offline_operator_handoff",
            "live_mutation": False,
            "method": "POST",
            "path": "/v1/cards/events/batch",
            "content_type": "application/json",
            "idempotency": "event_id_and_event_digest",
            "required_headers": [
                "Authorization",
                "Content-Type",
                "X-Hapa-Origin-Node",
            ],
            "origin_header": ORIGIN_NODE,
            "body": {"events": events},
            "acknowledgement_required": "durable_postgres_receipt",
        },
    }
    package["package_digest"] = digest(package)
    package["package_id"] = "urn:hapa:language:card-plane-package:%s" % package[
        "package_digest"
    ][7:]
    return package


def validate_export_package(value: Any) -> Dict[str, Any]:
    package = _mapping(value, "package")
    _exact_fields(
        package,
        {
            "schema_version", "origin", "truth_state", "cards",
            "anvil_validation", "overwind_handoff", "package_digest", "package_id",
        },
        "package",
    )
    if package["schema_version"] != EXPORT_SCHEMA or package["truth_state"] not in DELIVERY_TRUTH_STATES:
        raise CardPlaneError("unsupported Card-plane package")
    if package["origin"] != {
        "node": ORIGIN_NODE,
        "custody": "native_authoring_retained",
        "content_truth": "candidate_not_accepted_for_teaching",
    }:
        raise CardPlaneError("Card-plane package origin custody is invalid")
    cards = package["cards"]
    rows = _closed_package_rows(cards)
    events: List[Dict[str, Any]] = []
    envelopes: List[Dict[str, Any]] = []
    for row in rows:
        envelope = validate_card_envelope(row["envelope"])
        event = validate_card_event(row["event"])
        _package_candidate_code(row["candidate_code"], envelope)
        if canonical_json(envelope) != canonical_json(event["payload"]["card"]):
            raise CardPlaneError(
                "package envelope differs from the delivered event envelope"
            )
        if row["card_id"] != envelope["card_id"] or event["card_id"] != row["card_id"]:
            raise CardPlaneError("package Card identities differ")
        if row["source_digest"] != envelope["content"]["digest"]:
            raise CardPlaneError("package source digest mismatch")
        if row["member_digest"] != digest({"envelope": envelope, "event": event}):
            raise CardPlaneError("package member digest mismatch")
        events.append(event)
        envelopes.append(envelope)
    _validate_committed_catalog(rows)
    handoff = _mapping(package["overwind_handoff"], "overwind_handoff")
    _exact_fields(
        handoff,
        {
            "mode", "live_mutation", "method", "path", "content_type",
            "idempotency", "required_headers", "origin_header", "body",
            "acknowledgement_required",
        },
        "overwind_handoff",
    )
    expected_handoff = {
        "mode": "offline_operator_handoff",
        "live_mutation": False,
        "method": "POST",
        "path": "/v1/cards/events/batch",
        "content_type": "application/json",
        "idempotency": "event_id_and_event_digest",
        "required_headers": [
            "Authorization",
            "Content-Type",
            "X-Hapa-Origin-Node",
        ],
        "origin_header": ORIGIN_NODE,
        "body": {
            "events": sorted(
                events,
                key=lambda item: (item["origin"]["sequence"], item["event_id"]),
            )
        },
        "acknowledgement_required": "durable_postgres_receipt",
    }
    if (
        handoff["live_mutation"] is not False
        or canonical_json(handoff) != canonical_json(expected_handoff)
    ):
        raise CardPlaneError("Overwind handoff is not the closed offline contract")
    report = _mapping(package["anvil_validation"], "anvil_validation")
    if (
        report.get("live_call") is not False
        or report.get("forge") is not False
        or report.get("apply") is not False
        or report.get("source_unchanged") is not True
    ):
        raise CardPlaneError(
            "Anvil validation report does not match package envelopes"
        )
    unsigned_report = copy.deepcopy(report)
    report_digest = unsigned_report.pop("report_digest", None)
    if report_digest != digest(unsigned_report):
        raise CardPlaneError("Anvil validation report digest mismatch")
    expected_report = build_anvil_validation_report(envelopes)
    if canonical_json(report) != canonical_json(expected_report):
        raise CardPlaneError(
            "Anvil validation report does not match package envelopes"
        )
    unsigned = copy.deepcopy(package)
    package_digest = unsigned.pop("package_digest")
    package_id = unsigned.pop("package_id")
    if package_digest != digest(unsigned):
        raise CardPlaneError("Card-plane package digest mismatch")
    if package_id != "urn:hapa:language:card-plane-package:%s" % package_digest[7:]:
        raise CardPlaneError("Card-plane package identity mismatch")
    return package
