"""Selective peer bundles and the app-local Hypercore process boundary.

This module owns the policy above Hypercore.  Hypercore authenticates an
append-only byte history; these helpers decide which Hapa Language bytes may be
published, how a peer is trusted, and how selected Card bundles are projected.
No private learner event is made public by changing a flag: publication always
constructs a new, minimized public event.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

from .constants import project_root
from .events import (
    GENESIS_DIGEST,
    canonical_json,
    create_event,
    sha256_hex,
    utc_now,
    validate_event,
)
from .interchange import build_jsonld_bundle, import_jsonld_bundle
from .storage import scan_public_payload


PEER_BUNDLE_SCHEMA = "hapa.language.peer-card-bundle.v1"
CATALOG_SCHEMA = "hapa.language.peer-catalog.v1"
PROJECTION_SCHEMA = "hapa.language.peer-projection.v1"
SIDECAR_PROTOCOL = "hapa.language.hypercore-sidecar.v1"
TRUST_STATES = frozenset({"trusted", "unknown", "blocked"})
GRAPH_CLOSURE_ROLES = frozenset(
    {"focal", "contrast", "frame", "construal", "construction", "form", "residual"}
)
SYNC_STATES = frozenset(
    {"unavailable", "degraded", "pending", "acknowledged", "partial", "quarantined"}
)


class PeerSyncError(RuntimeError):
    """Raised when a peer bundle or sidecar request cannot be used safely."""


class HypercoreUnavailable(PeerSyncError):
    """Raised when the optional Node/Hypercore adapter cannot run."""


@dataclass(frozen=True)
class QuarantineReceipt:
    event_id: str
    digest: Optional[str]
    key_id: Optional[str]
    trust_state: str
    reason: str
    errors: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "digest": self.digest,
            "key_id": self.key_id,
            "trust_state": self.trust_state,
            "reason": self.reason,
            "errors": list(self.errors),
        }


class PeerTrustPolicy:
    """Explicit signing-key pins.  Claimed actor/feed aliases carry no trust.

    A remote event controls its own ``actor_id`` and ``feed_id`` strings.  Those
    names therefore cannot inherit a trust decision.  Only the exact key ID
    covered by signature verification is looked up here.
    """

    def __init__(self, states: Optional[Mapping[str, str]] = None) -> None:
        self._states: Dict[str, str] = {}
        for peer, state in (states or {}).items():
            self.set(str(peer), str(state))

    def set(self, key_id: str, state: str) -> None:
        if state not in TRUST_STATES:
            raise ValueError("trust state must be trusted, unknown, or blocked")
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("signing key identity must be a non-empty string")
        self._states[key_id] = state

    def state_for(self, event: Mapping[str, Any]) -> str:
        candidate = event.get("key_id")
        if isinstance(candidate, str) and candidate in self._states:
            return self._states[candidate]
        return "unknown"

    def as_dict(self) -> Dict[str, str]:
        return dict(sorted(self._states.items()))


# Public name used by the peer import boundary; the earlier policy name remains
# compatible for callers that already adopted it.
TrustRegistry = PeerTrustPolicy


def _require_public(value: Any, *, path: str = "payload") -> None:
    violations = scan_public_payload(value, path=path)
    if violations:
        raise PeerSyncError("private fields denied: " + ";".join(violations))


def _require_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PeerSyncError("%s must be a non-empty string" % name)
    return value


def _identity(item: Mapping[str, Any]) -> Tuple[str, str]:
    identity = item.get("identity")
    if not isinstance(identity, Mapping):
        raise PeerSyncError("projected object has no identity")
    return (
        _require_string(identity.get("global_id"), "identity.global_id"),
        _require_string(identity.get("version"), "identity.version"),
    )


def _normalized_media(media: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for index, raw in enumerate(media):
        if not isinstance(raw, Mapping):
            raise PeerSyncError("media[%d] must be an object" % index)
        item = copy.deepcopy(dict(raw))
        digest = _require_string(item.get("digest"), "media[%d].digest" % index)
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise PeerSyncError("media[%d].digest must be a lowercase SHA-256" % index)
        item.setdefault("required", False)
        item.setdefault("available", False)
        item.setdefault("fallback", "Text-only explanation remains available.")
        if not isinstance(item["required"], bool) or not isinstance(item["available"], bool):
            raise PeerSyncError("media availability flags must be booleans")
        _require_public(item, path="media[%d]" % index)
        result.append(item)
    result.sort(key=lambda item: (item["digest"], canonical_json(item)))
    return result


def _chain_parent(feed_sequence: int, previous_digest: Optional[str]) -> str:
    if not isinstance(feed_sequence, int) or isinstance(feed_sequence, bool) or feed_sequence < 0:
        raise PeerSyncError("feed_sequence must be a non-negative integer")
    if feed_sequence == 0:
        if previous_digest not in {None, "", GENESIS_DIGEST}:
            raise PeerSyncError("a genesis bundle event cannot name another parent")
        return GENESIS_DIGEST
    if (
        not isinstance(previous_digest, str)
        or len(previous_digest) != 64
        or any(char not in "0123456789abcdef" for char in previous_digest)
        or previous_digest == GENESIS_DIGEST
    ):
        raise PeerSyncError("a non-genesis bundle event requires its predecessor digest")
    return previous_digest


def _selected_source_registry(
    card: Mapping[str, Any], source_registry: Mapping[str, Any]
) -> Dict[str, Any]:
    """Minimize the shared registry to the sources referenced by this Card."""

    refs = card.get("graph_refs")
    if not isinstance(refs, Mapping):
        raise PeerSyncError("Card graph_refs must be an object")
    wanted: Set[str] = set()
    for role in ("source", "evidence"):
        values = refs.get(role)
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise PeerSyncError("Card graph_refs.%s must be an array of IDs" % role)
        wanted.update(values)
    result = copy.deepcopy(dict(source_registry))
    raw_sources = source_registry.get("sources", [])
    if not isinstance(raw_sources, list):
        raise PeerSyncError("source_registry.sources must be an array")
    selected = []
    found: Set[str] = set()
    for raw in raw_sources:
        if not isinstance(raw, Mapping):
            raise PeerSyncError("source_registry source must be an object")
        identity = raw.get("identity")
        source_id = identity.get("global_id") if isinstance(identity, Mapping) else None
        if source_id in wanted:
            selected.append(copy.deepcopy(dict(raw)))
            found.add(str(source_id))
    missing = sorted(wanted - found)
    if missing:
        raise PeerSyncError("Card source references are missing: " + ",".join(missing))
    selected.sort(key=lambda item: str(item["identity"]["global_id"]))
    result["sources"] = selected
    return result


def _global_ids(items: Any, *, path: str) -> List[str]:
    if not isinstance(items, list):
        raise PeerSyncError(path + " must be an array")
    result: List[str] = []
    for index, raw in enumerate(items):
        if not isinstance(raw, Mapping):
            raise PeerSyncError("%s[%d] must be an object" % (path, index))
        identity = raw.get("identity")
        if not isinstance(identity, Mapping):
            raise PeerSyncError("%s[%d] has no identity" % (path, index))
        result.append(_require_string(identity.get("global_id"), "%s[%d].identity.global_id" % (path, index)))
    if len(result) != len(set(result)):
        raise PeerSyncError(path + " contains duplicate identities")
    return result


def _assert_exact_bundle_closure(
    card: Mapping[str, Any],
    graph: Mapping[str, Any],
    claims: Sequence[Mapping[str, Any]],
    sources: Sequence[Mapping[str, Any]],
) -> None:
    """Require exactly the objects referenced by one Card, with no foreign set."""

    refs = card.get("graph_refs")
    if not isinstance(refs, Mapping):
        raise PeerSyncError("Card graph_refs must be an object")
    expected_graph: Set[str] = set()
    for role in GRAPH_CLOSURE_ROLES | {"claim", "source", "evidence"}:
        values = refs.get(role)
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise PeerSyncError("Card graph_refs.%s must be an array of IDs" % role)
        if role in GRAPH_CLOSURE_ROLES:
            expected_graph.update(values)
    actual_graph = set(_global_ids(graph.get("objects"), path="graph.objects"))
    expected_claims = set(refs.get("claim", []))
    actual_claims = set(_global_ids(list(claims), path="claims"))
    expected_sources = set(refs.get("source", [])) | set(refs.get("evidence", []))
    actual_sources = set(_global_ids(list(sources), path="sources"))
    failures = []
    for label, expected, actual in (
        ("graph", expected_graph, actual_graph),
        ("claim", expected_claims, actual_claims),
        ("source", expected_sources, actual_sources),
    ):
        missing = sorted(expected - actual)
        foreign = sorted(actual - expected)
        if missing:
            failures.append("%s_missing:%s" % (label, ",".join(missing)))
        if foreign:
            failures.append("%s_foreign:%s" % (label, ",".join(foreign)))
    if failures:
        raise PeerSyncError("bundle closure mismatch: " + ";".join(failures))

    for index, claim in enumerate(claims):
        subject_id = claim.get("subject_id")
        if not isinstance(subject_id, str) or subject_id not in expected_graph:
            raise PeerSyncError(
                "bundle closure mismatch: claim_subject_foreign:%s"
                % (subject_id if isinstance(subject_id, str) else "invalid")
            )
        evidence = claim.get("evidence")
        if not isinstance(evidence, list) or not all(isinstance(value, str) for value in evidence):
            raise PeerSyncError("claims[%d].evidence must be an array of source IDs" % index)
        foreign_evidence = sorted(set(evidence) - expected_sources)
        if foreign_evidence:
            raise PeerSyncError(
                "bundle closure mismatch: claim_evidence_foreign:" + ",".join(foreign_evidence)
            )
        facets = claim.get("validation_facets")
        if not isinstance(facets, list):
            raise PeerSyncError("claims[%d].validation_facets must be an array" % index)
        for facet_index, facet in enumerate(facets):
            if not isinstance(facet, Mapping):
                raise PeerSyncError(
                    "claims[%d].validation_facets[%d] must be an object"
                    % (index, facet_index)
                )
            facet_evidence = facet.get("evidence_ids")
            if not isinstance(facet_evidence, list) or not all(
                isinstance(value, str) for value in facet_evidence
            ):
                raise PeerSyncError(
                    "claims[%d].validation_facets[%d].evidence_ids must be an array of source IDs"
                    % (index, facet_index)
                )
            foreign_facet_evidence = sorted(set(facet_evidence) - expected_sources)
            if foreign_facet_evidence:
                raise PeerSyncError(
                    "bundle closure mismatch: claim_facet_evidence_foreign:"
                    + ",".join(foreign_facet_evidence)
                )


def _assert_imported_bundle_closure(
    event: Mapping[str, Any], imported: Mapping[str, Any]
) -> None:
    cards = imported.get("cards")
    graphs = imported.get("graphs")
    claims = imported.get("claims")
    sources = imported.get("sources")
    if not isinstance(cards, list) or len(cards) != 1:
        raise PeerSyncError("peer bundle must contain exactly one Card")
    if not isinstance(graphs, list) or len(graphs) != 1:
        raise PeerSyncError("peer bundle must contain exactly one meaning graph")
    if not isinstance(claims, list) or not isinstance(sources, list):
        raise PeerSyncError("peer bundle claim/source sets are invalid")
    card = cards[0]
    payload = event.get("payload")
    card_id, card_version = _identity(card)
    if (
        not isinstance(payload, Mapping)
        or payload.get("card_id") != card_id
        or payload.get("card_version") != card_version
        or event.get("aggregate_id") != card_id
        or event.get("aggregate_type") != "card_bundle"
    ):
        raise PeerSyncError("peer bundle Card identity does not match its signed envelope")
    _assert_exact_bundle_closure(card, graphs[0], claims, sources)


def build_card_bundle(
    *,
    card: Mapping[str, Any],
    graph: Mapping[str, Any],
    claim_set: Mapping[str, Any],
    source_registry: Mapping[str, Any],
    signer: Any,
    feed_id: str,
    actor_id: str,
    generated_at: Optional[str] = None,
    feed_sequence: int = 0,
    previous_digest: Optional[str] = None,
    event_id: Optional[str] = None,
    bundle_id: Optional[str] = None,
    media: Sequence[Mapping[str, Any]] = (),
    provenance: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Build one signed, selectively replicable Card-bundle event.

    The JSON-LD payload is validated by the ordinary interchange contract first;
    the recursive publication scanner then denies private learner keys/canaries.
    Supplying a fixed ``generated_at`` makes the complete result reproducible.
    """

    when = generated_at or utc_now()
    validated_card_id, card_version = _identity(card)
    chosen_bundle_id = bundle_id or (
        "urn:hapa:language:peer-bundle:"
        + sha256_hex(validated_card_id + "@" + card_version)
    )
    selected_registry = _selected_source_registry(card, source_registry)
    raw_claims = claim_set.get("claims")
    if not isinstance(raw_claims, list):
        raise PeerSyncError("claim_set.claims must be an array")
    _assert_exact_bundle_closure(
        card,
        graph,
        raw_claims,
        selected_registry.get("sources", []),
    )
    interchange = build_jsonld_bundle(
        bundle_id=chosen_bundle_id,
        generated_at=when,
        cards=[card],
        graphs=[graph],
        claim_sets=[claim_set],
        source_registry=selected_registry,
        provenance=dict(
            provenance
            or {
                "custody": "origin_signed_selective_bundle",
                "truth_state": "candidate_not_accepted_for_teaching",
            }
        ),
    )
    normalized_media = _normalized_media(media)
    scope = card.get("scope") if isinstance(card.get("scope"), Mapping) else {}
    contents: Dict[str, Any] = {
        "schema_version": PEER_BUNDLE_SCHEMA,
        "kind": "card_bundle",
        "bundle_id": chosen_bundle_id,
        "card_id": validated_card_id,
        "card_version": card_version,
        "languages": sorted(set(str(value) for value in card.get("languages", []))),
        "communities": sorted(
            set(
                str(value)
                for value in (
                    scope.get("communities", [])
                    if isinstance(scope.get("communities"), list)
                    else [scope.get("community")]
                    if scope.get("community")
                    else []
                )
            )
        ),
        "availability": copy.deepcopy(dict(card.get("availability", {}))),
        "media": normalized_media,
        "interchange": interchange,
    }
    contents["content_digest"] = sha256_hex(canonical_json(contents))
    _require_public(contents)
    chosen_event_id = event_id or (
        "urn:hapa:language:event:peer-bundle:" + contents["content_digest"]
    )
    return create_event(
        event_type="peer.card_bundle.published",
        aggregate_id=validated_card_id,
        aggregate_type="card_bundle",
        aggregate_version=1,
        feed_id=_require_string(feed_id, "feed_id"),
        feed_sequence=feed_sequence,
        previous_digest=_chain_parent(feed_sequence, previous_digest),
        actor_id=_require_string(actor_id, "actor_id"),
        payload=contents,
        privacy_class="public_knowledge",
        export_class="public_feed",
        event_id=chosen_event_id,
        occurred_at=when,
        signer=signer,
    )


build_selective_card_bundle = build_card_bundle


def catalog_entry_from_bundle(
    bundle_event: Mapping[str, Any],
    *,
    feed_key: str,
    block_index: int,
    feed_length: int,
) -> Dict[str, Any]:
    payload = bundle_event.get("payload")
    if not isinstance(payload, Mapping) or payload.get("schema_version") != PEER_BUNDLE_SCHEMA:
        raise PeerSyncError("catalog entry requires a peer Card bundle event")
    if (
        not isinstance(block_index, int)
        or isinstance(block_index, bool)
        or block_index < 1
        or not isinstance(feed_length, int)
        or isinstance(feed_length, bool)
        or feed_length <= block_index
    ):
        raise PeerSyncError("catalog feed position is invalid")
    if len(feed_key) != 64 or any(char not in "0123456789abcdef" for char in feed_key):
        raise PeerSyncError("feed_key must be a lowercase 32-byte hex key")
    result = {
        "bundle_id": payload["bundle_id"],
        "card_id": payload["card_id"],
        "card_version": payload["card_version"],
        "languages": sorted(payload.get("languages", [])),
        "communities": sorted(payload.get("communities", [])),
        "availability": copy.deepcopy(payload.get("availability", {})),
        "media": copy.deepcopy(payload.get("media", [])),
        "feed_key": feed_key,
        "block_index": block_index,
        "feed_length": feed_length,
        "event_id": bundle_event.get("event_id"),
        "digest": bundle_event.get("digest"),
    }
    _require_public(result, path="catalog_entry")
    return result


def build_catalog_metadata(
    entries: Sequence[Mapping[str, Any]],
    *,
    signer: Any,
    feed_id: str,
    actor_id: str,
    generated_at: Optional[str] = None,
    feed_sequence: int = 0,
    previous_digest: Optional[str] = None,
    event_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a signed catalog event containing deterministic selection metadata."""

    when = generated_at or utc_now()
    normalized: List[Dict[str, Any]] = []
    required = {
        "bundle_id",
        "card_id",
        "card_version",
        "feed_key",
        "block_index",
        "feed_length",
        "event_id",
        "digest",
    }
    for index, raw in enumerate(entries):
        if not isinstance(raw, Mapping) or not required.issubset(raw):
            raise PeerSyncError("catalog entry %d is incomplete" % index)
        item = copy.deepcopy(dict(raw))
        _require_public(item, path="entries[%d]" % index)
        normalized.append(item)
    normalized.sort(
        key=lambda item: (
            str(item["card_id"]),
            str(item["card_version"]),
            str(item["feed_key"]),
            int(item["block_index"]),
        )
    )
    payload: Dict[str, Any] = {
        "schema_version": CATALOG_SCHEMA,
        "kind": "catalog",
        "generated_at": when,
        "entries": normalized,
    }
    payload["content_digest"] = sha256_hex(canonical_json(payload))
    chosen_event_id = event_id or (
        "urn:hapa:language:event:peer-catalog:" + payload["content_digest"]
    )
    return create_event(
        event_type="peer.catalog.published",
        aggregate_id="urn:hapa:language:peer-catalog",
        aggregate_type="peer_catalog",
        aggregate_version=1,
        feed_id=_require_string(feed_id, "feed_id"),
        feed_sequence=feed_sequence,
        previous_digest=_chain_parent(feed_sequence, previous_digest),
        actor_id=_require_string(actor_id, "actor_id"),
        payload=payload,
        privacy_class="public_knowledge",
        export_class="public_feed",
        event_id=chosen_event_id,
        occurred_at=when,
        signer=signer,
    )


build_catalog_event = build_catalog_metadata


def select_catalog_entries(
    catalog_event: Mapping[str, Any],
    *,
    card_ids: Iterable[str] = (),
    languages: Iterable[str] = (),
    communities: Iterable[str] = (),
    trust: Optional[Union[PeerTrustPolicy, Mapping[str, str]]] = None,
    verifier: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    if (trust is not None or verifier is not None):
        if trust is None or verifier is None:
            raise PeerSyncError("catalog trust and verifier must be supplied together")
        policy = trust if isinstance(trust, PeerTrustPolicy) else PeerTrustPolicy(trust)
        trust_state = policy.state_for(catalog_event)
        if trust_state != "trusted":
            raise PeerSyncError("catalog peer is %s" % trust_state)
        key_id = catalog_event.get("key_id")
        event_verifier = verifier.get(key_id) if isinstance(verifier, Mapping) else verifier
        validation = validate_event(
            catalog_event, verifier=event_verifier, require_signature=True
        )
        if not validation.ok:
            raise PeerSyncError("invalid catalog event: " + ";".join(validation.errors))
    payload = catalog_event.get("payload")
    if (
        not isinstance(payload, Mapping)
        or payload.get("kind") != "catalog"
        or payload.get("schema_version") != CATALOG_SCHEMA
    ):
        raise PeerSyncError("unsupported catalog event")
    violations = scan_public_payload(payload)
    if violations:
        raise PeerSyncError("catalog privacy scan failed: " + ";".join(violations))
    expected = sha256_hex(
        canonical_json({key: value for key, value in payload.items() if key != "content_digest"})
    )
    if payload.get("content_digest") != expected:
        raise PeerSyncError("catalog content digest mismatch")
    wanted_cards, wanted_languages, wanted_communities = (
        set(card_ids),
        set(languages),
        set(communities),
    )
    result = []
    for raw in payload.get("entries", []):
        if not isinstance(raw, Mapping):
            raise PeerSyncError("catalog entry is invalid")
        if wanted_cards and raw.get("card_id") not in wanted_cards:
            continue
        if wanted_languages and not wanted_languages.intersection(raw.get("languages", [])):
            continue
        if wanted_communities and not wanted_communities.intersection(raw.get("communities", [])):
            continue
        result.append(copy.deepcopy(dict(raw)))
    result.sort(key=lambda item: (item["card_id"], item["card_version"], item["feed_key"]))
    return result


def _content_digest_ok(payload: Mapping[str, Any]) -> bool:
    content = {key: value for key, value in payload.items() if key != "content_digest"}
    return payload.get("content_digest") == sha256_hex(canonical_json(content))


def _item_sort_key(item: Mapping[str, Any]) -> Tuple[str, str, str]:
    global_id, version = _identity(item)
    return global_id, version, sha256_hex(canonical_json(item))


def reconstruct_selected_bundles(
    events: Sequence[Mapping[str, Any]],
    *,
    trust: Union[PeerTrustPolicy, Mapping[str, str]],
    verifier: Any,
    available_media_digests: Iterable[str] = (),
) -> Dict[str, Any]:
    """Verify and deterministically reconstruct selected trusted bundle events.

    Unknown, blocked, malformed, tampered, and conflicting event identities are
    returned as quarantine receipts and never enter the projection.  Competing
    *object versions* remain visible as variants; they are not last-write-wins.
    """

    policy = trust if isinstance(trust, PeerTrustPolicy) else PeerTrustPolicy(trust)
    local_media = set(available_media_digests)
    quarantine: List[Dict[str, Any]] = []
    chain_candidates: List[Tuple[Mapping[str, Any], Dict[str, Any]]] = []

    ordered = sorted(
        events,
        key=lambda item: (
            str(item.get("feed_id", "")) if isinstance(item, Mapping) else "",
            int(item.get("feed_sequence", -1))
            if isinstance(item, Mapping) and isinstance(item.get("feed_sequence"), int)
            else -1,
            str(item.get("event_id", "")) if isinstance(item, Mapping) else "",
        ),
    )
    for raw in ordered:
        if not isinstance(raw, Mapping):
            quarantine.append(
                QuarantineReceipt("unknown", None, None, "unknown", "invalid_event", ("not_object",)).as_dict()
            )
            continue
        event_id = str(raw.get("event_id") or "unknown")
        digest = raw.get("digest") if isinstance(raw.get("digest"), str) else None
        key_id = raw.get("key_id") if isinstance(raw.get("key_id"), str) else None
        state = policy.state_for(raw)
        if state != "trusted":
            quarantine.append(
                QuarantineReceipt(event_id, digest, key_id, state, state + "_peer").as_dict()
            )
            continue
        event_verifier = verifier.get(key_id) if isinstance(verifier, Mapping) else verifier
        validation = validate_event(raw, verifier=event_verifier, require_signature=True)
        if not validation.ok:
            quarantine.append(
                QuarantineReceipt(
                    event_id,
                    digest,
                    key_id,
                    state,
                    "invalid_event",
                    validation.errors,
                ).as_dict()
            )
            continue
        payload = raw.get("payload")
        if (
            not isinstance(payload, Mapping)
            or payload.get("kind") != "card_bundle"
            or payload.get("schema_version") != PEER_BUNDLE_SCHEMA
            or not _content_digest_ok(payload)
        ):
            quarantine.append(
                QuarantineReceipt(event_id, digest, key_id, state, "invalid_bundle_contract").as_dict()
            )
            continue
        violations = scan_public_payload(raw, path="event")
        if violations:
            quarantine.append(
                QuarantineReceipt(
                    event_id, digest, key_id, state, "private_payload", tuple(violations)
                ).as_dict()
            )
            continue
        try:
            imported = import_jsonld_bundle(payload.get("interchange"))
        except Exception as exc:
            quarantine.append(
                QuarantineReceipt(
                    event_id,
                    digest,
                    key_id,
                    state,
                    "invalid_interchange",
                    (exc.__class__.__name__,),
                ).as_dict()
            )
            continue
        try:
            _assert_imported_bundle_closure(raw, imported)
        except PeerSyncError as exc:
            quarantine.append(
                QuarantineReceipt(
                    event_id,
                    digest,
                    key_id,
                    state,
                    "invalid_bundle_closure",
                    (str(exc),),
                ).as_dict()
            )
            continue
        chain_candidates.append((raw, imported))

    # Do not resolve a valid signed fork by stable-sort accident. Every trusted,
    # fully validated candidate at a colliding event identity or feed position
    # is quarantined, making the result invariant under input permutation.
    conflict_errors: Dict[int, Set[str]] = {}
    by_event_id: Dict[str, List[int]] = {}
    by_feed_position: Dict[Tuple[str, int], List[int]] = {}
    for index, (event, _) in enumerate(chain_candidates):
        by_event_id.setdefault(str(event["event_id"]), []).append(index)
        by_feed_position.setdefault(
            (str(event["feed_id"]), int(event["feed_sequence"])), []
        ).append(index)
    for indexes in by_event_id.values():
        if len({str(chain_candidates[index][0]["digest"]) for index in indexes}) > 1:
            for index in indexes:
                conflict_errors.setdefault(index, set()).add("event_id_digest_collision")
    for indexes in by_feed_position.values():
        identities = {
            (
                str(chain_candidates[index][0]["event_id"]),
                str(chain_candidates[index][0]["digest"]),
            )
            for index in indexes
        }
        if len(identities) > 1:
            for index in indexes:
                conflict_errors.setdefault(index, set()).add("feed_position_collision")

    filtered_candidates: List[Tuple[Mapping[str, Any], Dict[str, Any]]] = []
    duplicate_digests: Set[Tuple[str, int, str, str]] = set()
    deterministic_candidates = sorted(
        enumerate(chain_candidates),
        key=lambda item: (
            str(item[1][0]["feed_id"]),
            int(item[1][0]["feed_sequence"]),
            str(item[1][0]["event_id"]),
            str(item[1][0]["digest"]),
            str(item[1][0]["key_id"]),
        ),
    )
    for original_index, candidate in deterministic_candidates:
        event = candidate[0]
        if original_index in conflict_errors:
            quarantine.append(
                QuarantineReceipt(
                    str(event["event_id"]),
                    str(event["digest"]),
                    str(event["key_id"]),
                    "trusted",
                    "event_identity_conflict",
                    tuple(sorted(conflict_errors[original_index])),
                ).as_dict()
            )
            continue
        identity = (
            str(event["feed_id"]),
            int(event["feed_sequence"]),
            str(event["event_id"]),
            str(event["digest"]),
        )
        if identity in duplicate_digests:
            continue
        duplicate_digests.add(identity)
        filtered_candidates.append(candidate)
    chain_candidates = filtered_candidates

    accepted: List[Tuple[Mapping[str, Any], Dict[str, Any]]] = []
    grouped: Dict[str, List[Tuple[Mapping[str, Any], Dict[str, Any]]]] = {}
    for candidate in chain_candidates:
        grouped.setdefault(str(candidate[0]["feed_id"]), []).append(candidate)
    for feed_id, candidates in sorted(grouped.items()):
        candidates.sort(key=lambda item: (int(item[0]["feed_sequence"]), str(item[0]["event_id"])))
        previous = GENESIS_DIGEST
        expected_sequence = 0
        pinned_key_id: Optional[str] = None
        chain_broken = False
        for event, imported in candidates:
            errors: List[str] = []
            if chain_broken or event.get("feed_sequence") != expected_sequence:
                errors.append("feed_sequence_gap")
            if chain_broken or event.get("previous_digest") != previous:
                errors.append("previous_digest_mismatch")
            if errors:
                chain_broken = True
                quarantine.append(
                    QuarantineReceipt(
                        str(event["event_id"]),
                        str(event["digest"]),
                        str(event.get("key_id")) if event.get("key_id") is not None else None,
                        "trusted",
                        "invalid_feed_chain",
                        tuple(errors),
                    ).as_dict()
                )
                continue
            event_key_id = str(event["key_id"])
            if pinned_key_id is None:
                # The valid sequence-zero event establishes the cryptographic
                # origin of this claimed logical feed.  A separately trusted
                # key cannot adopt that feed ID by signing a descendant which
                # merely points at the genesis digest.
                pinned_key_id = event_key_id
            elif event_key_id != pinned_key_id:
                chain_broken = True
                quarantine.append(
                    QuarantineReceipt(
                        str(event["event_id"]),
                        str(event["digest"]),
                        event_key_id,
                        "trusted",
                        "feed_origin_key_splice",
                        ("signing_key_changed",),
                    ).as_dict()
                )
                continue
            accepted.append((event, imported))
            previous = str(event["digest"])
            expected_sequence += 1

    buckets: Dict[str, Dict[Tuple[str, str, str], Dict[str, Any]]] = {
        "cards": {},
        "graphs": {},
        "claims": {},
        "sources": {},
    }
    identity_variants: Dict[Tuple[str, str], Set[str]] = {}
    media: Dict[str, Dict[str, Any]] = {}
    event_ids: List[str] = []
    bundle_ids: List[str] = []
    declared_partial = False
    for event, imported in accepted:
        payload = event["payload"]
        event_ids.append(str(event["event_id"]))
        bundle_ids.append(str(payload["bundle_id"]))
        availability = payload.get("availability")
        if isinstance(availability, Mapping) and availability.get("state") != "available":
            declared_partial = True
        for category in buckets:
            for item in imported[category]:
                global_id, version, item_digest = _item_sort_key(item)
                buckets[category][(global_id, version, item_digest)] = copy.deepcopy(item)
                identity_variants.setdefault((global_id, version), set()).add(item_digest)
        for raw_media in payload.get("media", []):
            item = copy.deepcopy(dict(raw_media))
            digest = item["digest"]
            is_available = digest in local_media
            item["state"] = "available" if is_available else "missing"
            item["available"] = is_available
            if not is_available:
                item["placeholder"] = item.get(
                    "fallback", "Media is unavailable; use the text-only explanation."
                )
            media[digest] = item

    conflicts = [
        {"global_id": key[0], "version": key[1], "variant_digests": sorted(values)}
        for key, values in sorted(identity_variants.items())
        if len(values) > 1
    ]
    media_values = [media[key] for key in sorted(media)]
    missing_media = [item["digest"] for item in media_values if item["state"] == "missing"]
    projection: Dict[str, Any] = {
        "schema_version": PROJECTION_SCHEMA,
        "event_ids": sorted(set(event_ids)),
        "bundle_ids": sorted(set(bundle_ids)),
        "cards": [buckets["cards"][key] for key in sorted(buckets["cards"])],
        "graphs": [buckets["graphs"][key] for key in sorted(buckets["graphs"])],
        "claims": [buckets["claims"][key] for key in sorted(buckets["claims"])],
        "sources": [buckets["sources"][key] for key in sorted(buckets["sources"])],
        "media": media_values,
        "availability": {
            "state": "partial" if declared_partial or missing_media else "available",
            "missing_media": missing_media,
        },
        "conflicts": conflicts,
    }
    projection_digest = sha256_hex(canonical_json(projection))
    if not accepted:
        status = "quarantined" if quarantine else "partial"
    elif conflicts:
        status = "conflicted"
    elif projection["availability"]["state"] == "partial" or quarantine:
        status = "partial"
    else:
        status = "ready"
    return {
        "ok": bool(accepted) and not conflicts,
        "status": status,
        "trust_state": "trusted" if accepted else "untrusted",
        "projection": projection,
        "projection_digest": projection_digest,
        "accepted_event_ids": sorted(set(event_ids)),
        "quarantine": sorted(
            quarantine,
            key=lambda item: (
                item["event_id"],
                item["reason"],
                item.get("digest") or "",
                item.get("key_id") or "",
                item["trust_state"],
                canonical_json(item.get("errors", [])),
                canonical_json(item),
            ),
        ),
    }


reconstruct_bundles = reconstruct_selected_bundles
project_bundles = reconstruct_selected_bundles


class HypercoreSidecar:
    """Short-lived JSON client for ``sidecar/hypercore.mjs`` commands."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        script_path: Optional[Union[str, Path]] = None,
        node_binary: Optional[str] = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        # Preserve the caller's final path component so the Node boundary can
        # detect and reject a symlinked state root instead of silently following
        # it to an attacker-chosen location.
        self.state_root = Path(state_root).expanduser().absolute()
        self.script_path = Path(
            script_path or (project_root() / "sidecar" / "hypercore.mjs")
        ).resolve()
        self.node_binary = node_binary or shutil.which("node") or "node"
        self.timeout_seconds = float(timeout_seconds)

    def _command(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        if not self.script_path.is_file():
            raise HypercoreUnavailable("Hypercore sidecar script is unavailable")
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
            raise HypercoreUnavailable("Hypercore sidecar failed: %s" % exc) from exc
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        if not lines:
            raise HypercoreUnavailable(completed.stderr.strip() or "no sidecar response")
        try:
            response = json.loads(lines[-1])
        except json.JSONDecodeError as exc:
            raise HypercoreUnavailable("invalid JSON from Hypercore sidecar") from exc
        if completed.returncode != 0 or response.get("ok") is not True:
            error = response.get("error") if isinstance(response, Mapping) else None
            code = error.get("code") if isinstance(error, Mapping) else "sidecar_error"
            message = error.get("message") if isinstance(error, Mapping) else completed.stderr.strip()
            raise PeerSyncError("%s: %s" % (code, message or "Hypercore command failed"))
        return dict(response)

    def doctor(self) -> Dict[str, Any]:
        return self._command({"command": "doctor"})

    def init_feed(
        self, feed_id: str, *, feed_type: str, metadata: Optional[Mapping[str, Any]] = None
    ) -> Dict[str, Any]:
        return self._command(
            {
                "command": "feed.init",
                "feed_id": feed_id,
                "feed_type": feed_type,
                "metadata": dict(metadata or {}),
            }
        )

    def append(self, feed_id: str, event: Mapping[str, Any]) -> Dict[str, Any]:
        _require_public(event, path="event")
        return self._command(
            {
                "command": "feed.append",
                "feed_id": feed_id,
                # Preserve Python's canonical numeric spellings for digest parity.
                "event_canonical": canonical_json(event),
            }
        )

    def inspect(self, *, feed_id: Optional[str] = None, feed_key: Optional[str] = None) -> Dict[str, Any]:
        return self._command(
            {"command": "feed.inspect", "feed_id": feed_id, "feed_key": feed_key}
        )

    def verify(self, *, feed_id: Optional[str] = None, feed_key: Optional[str] = None) -> Dict[str, Any]:
        return self._command(
            {"command": "feed.verify", "feed_id": feed_id, "feed_key": feed_key}
        )

    def sync_select(
        self, *, host: str, port: int, selections: Sequence[Mapping[str, Any]], max_blocks: Optional[int] = None
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {
            "command": "sync-select",
            "host": host,
            "port": port,
            "selections": [dict(item) for item in selections],
        }
        if max_blocks is not None:
            request["max_blocks"] = max_blocks
        return self._command(request)


def sync_status(
    adapter: Optional[HypercoreSidecar],
    *,
    storage: Optional[Any] = None,
    event_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return only evidenced availability/pending/acknowledgement truth states."""

    if adapter is None or not adapter.script_path.is_file():
        return {
            "ok": True,
            "available": False,
            "status": "unavailable",
            "state": "local-unacknowledged",
            "reason": "hypercore_adapter_unavailable",
            "acknowledged": False,
        }
    try:
        doctor = adapter.doctor()
    except (PeerSyncError, HypercoreUnavailable) as exc:
        return {
            "ok": True,
            "available": False,
            "status": "unavailable",
            "state": "local-unacknowledged",
            "reason": str(exc),
            "acknowledged": False,
        }
    if doctor.get("status") != "available":
        return {
            "ok": True,
            "available": True,
            "status": "degraded",
            "state": "local-unacknowledged",
            "reason": doctor.get("reason", "hypercore_doctor_degraded"),
            "acknowledged": False,
            "doctor": doctor,
        }
    if storage is not None and event_id is not None:
        state = storage.publication_state(event_id)
        if state.get("acknowledged"):
            result = {
                "ok": True,
                "available": True,
                "status": "acknowledged",
                "state": "acknowledged",
                "acknowledged": True,
                "receipt": {
                    key: state.get(key)
                    for key in ("feed_key", "block_index", "feed_length", "event_id")
                },
                "doctor": doctor,
            }
            result["receipt"]["digest"] = state.get("event_digest")
            return result
        return {
            "ok": True,
            "available": True,
            "status": "pending",
            "state": "local-unacknowledged",
            "acknowledged": False,
            "doctor": doctor,
        }
    pending = storage.pending_publications() if storage is not None else []
    return {
        "ok": True,
        "available": True,
        "status": "pending" if pending else "available",
        "state": "local-unacknowledged" if pending else "idle",
        "acknowledged": False,
        "pending_count": len(pending),
        "doctor": doctor,
    }


__all__ = [
    "CATALOG_SCHEMA",
    "HypercoreSidecar",
    "HypercoreUnavailable",
    "PEER_BUNDLE_SCHEMA",
    "PROJECTION_SCHEMA",
    "PeerSyncError",
    "PeerTrustPolicy",
    "QuarantineReceipt",
    "TrustRegistry",
    "build_card_bundle",
    "build_catalog_event",
    "build_catalog_metadata",
    "build_selective_card_bundle",
    "catalog_entry_from_bundle",
    "project_bundles",
    "reconstruct_bundles",
    "reconstruct_selected_bundles",
    "select_catalog_entries",
    "sync_status",
]
