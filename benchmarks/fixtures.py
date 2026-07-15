"""Deterministic synthetic fixtures used only for engineering load probes.

These fixtures deliberately reuse the *shape* of committed candidate Cards. They
are not new linguistic content, evidence, community review, or pedagogy.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Mapping, Tuple

from hapa_language.events import GENESIS_DIGEST, canonical_json, create_event, sha256_hex
from hapa_language.peer_snapshots import SNAPSHOT_SCHEMA


FIXTURE_SCHEMA = "hapa.language.performance-fixtures.v1"
FIXTURE_NAMESPACE = uuid.UUID("5bc18163-7dc7-51cb-9aa0-24dc15be37d1")
DEFAULT_FIXTURE_IDENTITIES = {
    "catalog_99": "759d9345ece3e3adb6f3c5c20d3e4cea86d72b829cd3fcc01a23925d131838df",
    "private_events_5000_state_512": "0e027e5aec581f626a06d1c7a8e85dd4312b5153da3f08a0e9f46dfb96ce1e9d",
    "peer_snapshot_100_objects_25": "3cc74baf485bec488daad1bf8d3c020a24373a7916006464e8aed18623efa107",
}
UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-"
    r"[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}"
)
SOURCE_URI_PREFIX = "hapa://hapa.language/source/"
BASE_CODES = tuple("C%02d" % index for index in range(1, 11))


def _json_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def _rewrite_string(value: str, *, source_code: str, clone_code: str) -> str:
    """Rewrite one committed Card template into an isolated synthetic identity."""

    if value.startswith(SOURCE_URI_PREFIX):
        return value

    def replace_uuid(match: re.Match[str]) -> str:
        return str(
            uuid.uuid5(
                FIXTURE_NAMESPACE,
                "%s:%s" % (clone_code, match.group(0).lower()),
            )
        )

    rewritten = UUID_PATTERN.sub(replace_uuid, value)
    return re.sub(
        r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(source_code),
        lambda match: clone_code.lower()
        if match.group(0).islower()
        else clone_code,
        rewritten,
        flags=re.IGNORECASE,
    )


def rewrite_card_template(value: Any, *, source_code: str, clone_code: str) -> Any:
    """Return a deep, deterministic clone with new non-source public identities."""

    if isinstance(value, str):
        return _rewrite_string(
            value, source_code=source_code, clone_code=clone_code
        )
    if isinstance(value, list):
        return [
            rewrite_card_template(
                item, source_code=source_code, clone_code=clone_code
            )
            for item in value
        ]
    if isinstance(value, Mapping):
        return {
            key: rewrite_card_template(
                item, source_code=source_code, clone_code=clone_code
            )
            for key, item in value.items()
        }
    return copy.deepcopy(value)


def _read_json(path: Path) -> Dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("fixture source must be an object: %s" % path)
    return value


def _write_json(path: Path, value: Mapping[str, Any]) -> bytes:
    payload = _json_bytes(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return payload


def build_synthetic_catalog(
    source_data_root: Path, target_root: Path, *, card_count: int
) -> Dict[str, Any]:
    """Build a closed synthetic catalog from the ten committed Card shapes.

    Every cloned Card/graph/claim identity is deterministically namespaced. Source
    registry identities remain real committed references because the fixture is
    exercising closure validation, not inventing new evidence.
    """

    if card_count < 1:
        raise ValueError("card_count must be positive")
    if card_count > 99:
        raise ValueError(
            "card_count exceeds the current closed C01-C99 catalog identity contract"
        )
    source_data_root = Path(source_data_root)
    target_root = Path(target_root)
    target_root.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()

    registry = _read_json(source_data_root / "source-registry.json")
    registry_bytes = _write_json(target_root / "source-registry.json", registry)
    hasher.update(b"source-registry.json\0" + registry_bytes)

    source_index = _read_json(source_data_root / "index.json")
    entries_by_code = {
        str(entry["candidate_code"]): entry for entry in source_index["cards"]
    }
    cards = []
    profiles = []

    for number in range(1, card_count + 1):
        source_code = BASE_CODES[(number - 1) % len(BASE_CODES)]
        clone_code = "C%02d" % number
        source_entry = entries_by_code[source_code]
        lower_source = source_code.lower()
        lower_clone = clone_code.lower()

        documents = {
            "cards/%s.json" % lower_clone: _read_json(
                source_data_root / str(source_entry["path"])
            ),
            "graph/%s.json" % lower_clone: _read_json(
                source_data_root / "graph" / (lower_source + ".json")
            ),
            "claims/%s.json" % lower_clone: _read_json(
                source_data_root / "claims" / (lower_source + ".json")
            ),
            "recommendations/%s.json" % lower_clone: _read_json(
                source_data_root / "recommendations" / (lower_source + ".json")
            ),
        }
        rewritten = {
            relative: rewrite_card_template(
                value, source_code=source_code, clone_code=clone_code
            )
            for relative, value in documents.items()
        }
        for relative in sorted(rewritten):
            payload = _write_json(target_root / relative, rewritten[relative])
            hasher.update(relative.encode("utf-8") + b"\0" + payload)

        entry = rewrite_card_template(
            source_entry, source_code=source_code, clone_code=clone_code
        )
        entry["candidate_code"] = clone_code
        entry["path"] = "cards/%s.json" % lower_clone
        entry["title"] = "%s · synthetic load clone" % clone_code
        cards.append(entry)
        profiles.append(
            {
                "candidate_code": clone_code,
                "path": "recommendations/%s.json" % lower_clone,
            }
        )

    index = {
        "schema_version": "hapa.language.content-index.v1",
        "version": "0.1.0-synthetic-performance",
        "cards": cards,
    }
    recommendation_index = {
        "schema_version": "hapa.language.recommendation-profile-index.v1",
        "policy_version": "hapa.language.recommendation-policy.v1",
        "profiles": profiles,
    }
    for relative, value in (
        ("index.json", index),
        ("recommendations/index.json", recommendation_index),
    ):
        payload = _write_json(target_root / relative, value)
        hasher.update(relative.encode("utf-8") + b"\0" + payload)

    return {
        "schema_version": FIXTURE_SCHEMA,
        "kind": "synthetic_closed_card_catalog",
        "card_count": card_count,
        "template_card_count": len(BASE_CODES),
        "content_digest": hasher.hexdigest(),
        "truth_status": "synthetic_engineering_fixture_not_linguistic_evidence",
    }


def synthetic_private_events(
    count: int, *, projection_state_bytes: int = 512
) -> Iterator[Dict[str, Any]]:
    """Yield one deterministic private feed and one projection per event."""

    if count < 1:
        raise ValueError("count must be positive")
    if projection_state_bytes < 0:
        raise ValueError("projection_state_bytes must be non-negative")
    previous = GENESIS_DIGEST
    start = datetime(2026, 7, 15, tzinfo=timezone.utc)
    padding = "x" * projection_state_bytes
    for index in range(count):
        number = index + 1
        event = create_event(
            event_type="performance.fixture.appended",
            aggregate_id="performance:projection:%08d" % number,
            aggregate_type="performance_fixture",
            aggregate_version=1,
            feed_id="hapa.language.performance.private",
            feed_sequence=index,
            previous_digest=previous,
            actor_id="hapa.language.actor.performance-fixture",
            payload={
                "fixture": True,
                "ordinal": number,
                "projection": {
                    "object_id": "performance:projection:%08d" % number,
                    "object_type": "performance_fixture",
                    "version": 1,
                    "operation": "upsert",
                    "state": {
                        "ordinal": number,
                        "padding": padding,
                        "truth_status": "synthetic_engineering_fixture",
                    },
                },
            },
            privacy_class="local_private",
            export_class="never",
            event_id="urn:hapa:language:performance:event:%08d" % number,
            occurred_at=(start + timedelta(milliseconds=index)).isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z"),
        )
        previous = str(event["digest"])
        yield event


def synthetic_peer_snapshot(
    version: int,
    *,
    object_count: int = 25,
    replica_id: str = "replica:performance",
) -> Dict[str, Any]:
    """Return a ready, custody-verified, content-addressed synthetic snapshot."""

    if version < 1 or object_count < 1:
        raise ValueError("version and object_count must be positive")
    objects = []
    for index in range(object_count):
        body = {
            "fixture": True,
            "replica_id": replica_id,
            "replica_version": version,
            "ordinal": index + 1,
            "truth_status": "synthetic_engineering_fixture",
        }
        objects.append(
            {
                "kind": "card_bundle",
                "digest": sha256_hex(canonical_json(body)),
                "body": body,
            }
        )
    return {
        "schema_version": SNAPSHOT_SCHEMA,
        "replica_id": replica_id,
        "replica_version": version,
        "source_peer_id": "peer:performance",
        "objects": objects,
        "heads": [objects[-1]["digest"]],
        "ancestry": [],
        "media": [],
        "custody": {
            "transport": "hypercore",
            "feed_key": "performance-feed-key",
            "feed_length": version,
            "receipt_digests": [sha256_hex("performance-receipt:%d" % version)],
            "verification_status": "verified",
        },
    }


def event_fixture_digest(count: int, *, projection_state_bytes: int = 512) -> str:
    """Digest the complete deterministic event stream without storing it."""

    hasher = hashlib.sha256()
    for event in synthetic_private_events(
        count, projection_state_bytes=projection_state_bytes
    ):
        hasher.update(_json_bytes(event))
        hasher.update(b"\n")
    return hasher.hexdigest()


def peer_fixture_digest(version: int, *, object_count: int = 25) -> str:
    return sha256_hex(canonical_json(synthetic_peer_snapshot(version, object_count=object_count)))
