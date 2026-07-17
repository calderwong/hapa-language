"""Bounded, non-authoritative Redis hot-result hints for Hapa Language.

The adapter in this module deliberately has no socket implementation.  A
runtime must inject one bounded, one-shot transport which executes each
canonical operation atomically against a *dedicated* loopback Redis instance.
Redis values contain only opaque Hapa identifiers, digests, timestamps, and
policy metadata.  Query text, corpus strings, learner data, and credentials are
never serialized into a cache request.

Even a validated cache hit is only an identity hint.  :meth:`resolve` always
hydrates and verifies the result through the authoritative SQLite loader.
Redis unavailability, restart, eviction, expiry, invalidation, or corruption
therefore changes performance, never truth.
"""

from __future__ import annotations

import datetime as _datetime
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .events import canonical_json, utc_now
from .hybrid_storage import (
    MAX_HOT_BYTES,
    MAX_HOT_ITEMS,
    MAX_HOT_TTL_SECONDS,
    HybridStorageError,
    encode_hot_query_record,
)


POLICY_SCHEMA = "hapa.language.redis-hot-cache-policy.v1"
ENTRY_SCHEMA = "hapa.language.redis-hot-cache-entry.v1"
OPERATION_SCHEMA = "hapa.language.redis-hot-cache-operation.v1"
TRANSPORT_RESPONSE_SCHEMA = "hapa.language.redis-hot-cache-transport-response.v1"
RESULT_SCHEMA = "hapa.language.redis-hot-cache-result.v1"
RESOLUTION_SCHEMA = "hapa.language.redis-hot-cache-resolution.v1"
AUTHORITATIVE_RESULT_SCHEMA = (
    "hapa.language.redis-hot-cache-authoritative-result.v1"
)

DEFAULT_MAX_MEMORY_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_KEY_COUNT = 4096
DEFAULT_MAX_VALUE_BYTES = 64 * 1024
DEFAULT_TTL_SECONDS = 300
DEFAULT_STREAM_MAX_ENTRIES = 4096
DEFAULT_STREAM_RETENTION_SECONDS = 24 * 60 * 60
DEFAULT_MAX_LOCK_COUNT = 256
DEFAULT_LOCK_TTL_SECONDS = 5
MAX_INVALIDATION_KEYS = 256
MAX_TRANSPORT_SECONDS = 5.0

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CACHE_KEY = re.compile(r"^hapa-language:v1:query:([0-9a-f]{64})$")
_OPAQUE_HAPA_ID = re.compile(
    r"^urn:hapa:[A-Za-z0-9._:/-]{1,384}:sha256:[0-9a-f]{64}$"
)
_INVALIDATION_TRIGGERS = frozenset(
    {"snapshot", "ranking", "eligibility", "card_retraction"}
)
_TRANSPORT_STATES = frozenset(
    {
        "stored",
        "hit",
        "miss",
        "evicted",
        "cardinality_rejected",
        "invalidated",
        "lock_acquired",
        "lock_contended",
        "lock_released",
        "lock_not_owned",
        "unavailable",
        "oom",
    }
)


class RedisHotCacheError(RuntimeError):
    """A local contract error whose message never contains input or secrets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


RedisHotCacheTransport = Callable[[str, bytes, float, Optional[str]], bytes]
# The loader deliberately accepts no cache hints.  Its query is independently
# evaluated against SQLite before the returned ordered identities are compared
# with Redis.  This keeps an untrusted cache value out of the truth path.
AuthoritativeLoader = Callable[[], Mapping[str, Any]]


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise RedisHotCacheError("digest_invalid", "%s must be a lowercase SHA-256" % field)
    return value


def _require_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > maximum
    ):
        raise RedisHotCacheError(
            "bound_invalid",
            "%s must be between %d and %d" % (field, minimum, maximum),
        )
    return value


def _parse_utc(value: Any, field: str) -> _datetime.datetime:
    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 64:
        raise RedisHotCacheError("timestamp_invalid", "%s must be bounded UTC" % field)
    try:
        parsed = _datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise RedisHotCacheError(
            "timestamp_invalid", "%s must be ISO-8601 UTC" % field
        ) from None
    if parsed.tzinfo != _datetime.timezone.utc:
        raise RedisHotCacheError("timestamp_invalid", "%s must be UTC" % field)
    return parsed


def _format_utc(value: _datetime.datetime) -> str:
    return value.astimezone(_datetime.timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")


def _canonical_copy(value: Any, *, code: str = "json_invalid") -> Any:
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise RedisHotCacheError(code, "value must be bounded canonical JSON") from None


def _policy_without_digest(policy: Mapping[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in policy.items() if key != "policy_sha256"}


def build_dedicated_redis_policy(
    *,
    max_memory_bytes: int = DEFAULT_MAX_MEMORY_BYTES,
    max_key_count: int = DEFAULT_MAX_KEY_COUNT,
    max_value_bytes: int = DEFAULT_MAX_VALUE_BYTES,
    default_ttl_seconds: int = DEFAULT_TTL_SECONDS,
    max_ttl_seconds: int = MAX_HOT_TTL_SECONDS,
    stream_max_entries: int = DEFAULT_STREAM_MAX_ENTRIES,
    stream_retention_seconds: int = DEFAULT_STREAM_RETENTION_SECONDS,
    max_lock_count: int = DEFAULT_MAX_LOCK_COUNT,
    lock_ttl_seconds: int = DEFAULT_LOCK_TTL_SECONDS,
) -> Dict[str, Any]:
    """Return the closed, deterministic policy for a dedicated Redis instance."""

    memory = _require_int(max_memory_bytes, "max_memory_bytes", 1024 * 1024, 8 * 1024**3)
    keys = _require_int(max_key_count, "max_key_count", 1, 1_000_000)
    value_bytes = _require_int(max_value_bytes, "max_value_bytes", 1024, MAX_HOT_BYTES)
    default_ttl = _require_int(
        default_ttl_seconds, "default_ttl_seconds", 1, MAX_HOT_TTL_SECONDS
    )
    max_ttl = _require_int(max_ttl_seconds, "max_ttl_seconds", 1, MAX_HOT_TTL_SECONDS)
    stream_entries = _require_int(
        stream_max_entries, "stream_max_entries", 1, 100_000
    )
    stream_seconds = _require_int(
        stream_retention_seconds, "stream_retention_seconds", 1, 7 * 24 * 60 * 60
    )
    locks = _require_int(max_lock_count, "max_lock_count", 1, keys)
    lock_ttl = _require_int(lock_ttl_seconds, "lock_ttl_seconds", 1, 30)
    if default_ttl > max_ttl:
        raise RedisHotCacheError("policy_invalid", "default TTL exceeds maximum TTL")
    # The application ceiling reserves at least half of maxmemory for Redis
    # metadata, the bounded registry, invalidation streams, and stampede locks.
    if keys * value_bytes > memory // 2:
        raise RedisHotCacheError(
            "policy_invalid", "key and value ceilings leave insufficient metadata reserve"
        )

    basis: Dict[str, Any] = {
        "schema_version": POLICY_SCHEMA,
        "namespace": "hapa-language:v1",
        "deployment": {
            "topology": "dedicated_single_purpose_loopback_instance",
            "literal_bind_hosts": ["127.0.0.1", "::1"],
            "database_count": 1,
            "persistence": "disabled_rebuildable_cache",
            "max_memory_bytes": memory,
            "redis_maxmemory_policy": "noeviction",
        },
        "values": {
            "max_key_count": keys,
            "max_value_bytes": value_bytes,
            "max_identity_count": MAX_HOT_ITEMS,
            "default_ttl_seconds": default_ttl,
            "max_ttl_seconds": max_ttl,
        },
        "eviction": {
            "owner": "application_atomic_operation",
            "order": [
                "priority_basis_points_ascending",
                "expires_at_ascending",
                "cache_key_utf8_ascending",
            ],
            "registry_cleanup": "remove_expired_before_count_or_eviction",
            "redis_oom_outcome": "typed_unavailable_then_sqlite_fallback",
        },
        "streams": {
            "allowed": ["invalidation", "eviction_tombstones"],
            "max_entries_each": stream_entries,
            "max_age_seconds": stream_seconds,
            "payload": "digests_reason_codes_and_timestamps_only",
        },
        "stampede": {
            "max_lock_count": locks,
            "lock_ttl_seconds": lock_ttl,
            "max_wait_budget_ms": 250,
            "acquisition": "one_atomic_attempt_without_spin_or_retry",
        },
        "transport": {
            "injected_only": True,
            "max_calls_per_operation": 1,
            "max_timeout_seconds": int(MAX_TRANSPORT_SECONDS),
            "max_request_bytes": value_bytes + 32 * 1024,
            "max_response_bytes": value_bytes + 32 * 1024,
        },
        "privacy": {
            "value_payload": "opaque_hapa_ids_and_digests_only",
            "raw_learner_data": False,
            "raw_private_data": False,
            "raw_corpus_text": False,
            "credentials": False,
        },
        "authority": {
            "canonical_store": "hapa_language_sqlite",
            "cache_role": "rebuildable_bounded_identity_hint_only",
            "authoritative_hydration_required": True,
            "cache_miss_or_failure_changes_truth": False,
        },
    }
    return {**basis, "policy_sha256": _digest_json(basis)}


def validate_dedicated_redis_policy(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RedisHotCacheError("policy_invalid", "Redis policy must be an object")
    policy = _canonical_copy(value, code="policy_invalid")
    try:
        rebuilt = build_dedicated_redis_policy(
            max_memory_bytes=policy["deployment"]["max_memory_bytes"],
            max_key_count=policy["values"]["max_key_count"],
            max_value_bytes=policy["values"]["max_value_bytes"],
            default_ttl_seconds=policy["values"]["default_ttl_seconds"],
            max_ttl_seconds=policy["values"]["max_ttl_seconds"],
            stream_max_entries=policy["streams"]["max_entries_each"],
            stream_retention_seconds=policy["streams"]["max_age_seconds"],
            max_lock_count=policy["stampede"]["max_lock_count"],
            lock_ttl_seconds=policy["stampede"]["lock_ttl_seconds"],
        )
    except (KeyError, TypeError, RedisHotCacheError):
        raise RedisHotCacheError("policy_invalid", "Redis policy is not closed") from None
    if canonical_json(rebuilt) != canonical_json(policy):
        raise RedisHotCacheError("policy_invalid", "Redis policy is not canonical")
    return policy


def _cache_key(value: Any) -> Tuple[str, str]:
    if not isinstance(value, str):
        raise RedisHotCacheError("cache_key_invalid", "cache key is invalid")
    matched = _CACHE_KEY.fullmatch(value)
    if matched is None:
        raise RedisHotCacheError("cache_key_invalid", "cache key is invalid")
    return value, matched.group(1)


def _bindings(
    *,
    snapshot_sha256: Any,
    ranking_sha256: Any,
    eligibility_sha256: Any,
    card_retraction_sha256: Any,
) -> Dict[str, str]:
    return {
        "snapshot_sha256": _require_digest(snapshot_sha256, "snapshot_sha256"),
        "ranking_sha256": _require_digest(ranking_sha256, "ranking_sha256"),
        "eligibility_sha256": _require_digest(
            eligibility_sha256, "eligibility_sha256"
        ),
        "card_retraction_sha256": _require_digest(
            card_retraction_sha256, "card_retraction_sha256"
        ),
    }


def build_redis_hot_cache_entry(
    hot_record: Mapping[str, Any],
    *,
    policy: Mapping[str, Any],
    instance_epoch_sha256: str,
    snapshot_sha256: str,
    ranking_sha256: str,
    eligibility_sha256: str,
    card_retraction_sha256: str,
    priority_basis_points: int = 5000,
) -> Dict[str, Any]:
    """Minimize a validated hot record into an opaque, digest-bound value."""

    normalized_policy = validate_dedicated_redis_policy(policy)
    epoch = _require_digest(instance_epoch_sha256, "instance_epoch_sha256")
    binding = _bindings(
        snapshot_sha256=snapshot_sha256,
        ranking_sha256=ranking_sha256,
        eligibility_sha256=eligibility_sha256,
        card_retraction_sha256=card_retraction_sha256,
    )
    priority = _require_int(
        priority_basis_points, "priority_basis_points", 0, 10_000
    )
    try:
        encode_hot_query_record(hot_record)
    except HybridStorageError:
        raise RedisHotCacheError(
            "hot_record_invalid", "hot query record failed its source contract"
        ) from None
    record = _canonical_copy(hot_record, code="hot_record_invalid")
    cache_key, query_sha256 = _cache_key(record.get("cache_key"))
    if record.get("query_sha256") != query_sha256:
        raise RedisHotCacheError("hot_record_invalid", "hot record query binding is invalid")
    ttl = _require_int(
        record.get("ttl_seconds"),
        "ttl_seconds",
        1,
        normalized_policy["values"]["max_ttl_seconds"],
    )
    measured = _parse_utc(record.get("measured_at"), "measured_at")
    expires = _parse_utc(record.get("expires_at"), "expires_at")
    if expires - measured != _datetime.timedelta(seconds=ttl):
        raise RedisHotCacheError("hot_record_invalid", "hot record TTL is inconsistent")
    result = record.get("result")
    items = result.get("items") if isinstance(result, Mapping) else None
    if not isinstance(items, list) or len(items) > normalized_policy["values"]["max_identity_count"]:
        raise RedisHotCacheError("hot_record_invalid", "hot record identity count is invalid")
    identities = []
    seen = set()
    for item in items:
        identity = item.get("identity") if isinstance(item, Mapping) else None
        if not isinstance(identity, str) or _OPAQUE_HAPA_ID.fullmatch(identity) is None:
            raise RedisHotCacheError(
                "privacy_ineligible",
                "hot result identities must be opaque digest-bound Hapa identifiers",
            )
        if identity in seen:
            raise RedisHotCacheError("hot_record_invalid", "hot result identities repeat")
        seen.add(identity)
        identities.append(identity)
    snapshot_id = result.get("snapshot_id") if isinstance(result, Mapping) else None
    if not isinstance(snapshot_id, str) or not snapshot_id or len(snapshot_id.encode("utf-8")) > 512:
        raise RedisHotCacheError("hot_record_invalid", "hot result snapshot identity is invalid")

    basis: Dict[str, Any] = {
        "schema_version": ENTRY_SCHEMA,
        "cache_key": cache_key,
        "query_sha256": query_sha256,
        "source_result_sha256": _require_digest(
            record.get("source_result_sha256"), "source_result_sha256"
        ),
        "source_snapshot_id_sha256": hashlib.sha256(
            snapshot_id.encode("utf-8")
        ).hexdigest(),
        **binding,
        "identity_ids": identities,
        "identity_count": len(identities),
        "priority_basis_points": priority,
        "measured_at": _format_utc(measured),
        "expires_at": _format_utc(expires),
        "ttl_seconds": ttl,
        "policy_sha256": normalized_policy["policy_sha256"],
        "instance_epoch_sha256": epoch,
        "authority": {
            "canonical_store": "hapa_language_sqlite",
            "role": "rebuildable_opaque_identity_hint_only",
            "authoritative_hydration_required": True,
            "contains_raw_learner_private_or_corpus_content": False,
        },
    }
    entry = {**basis, "entry_sha256": _digest_json(basis)}
    validate_redis_hot_cache_entry(entry, policy=normalized_policy)
    return entry


def validate_redis_hot_cache_entry(
    value: Any, *, policy: Mapping[str, Any]
) -> Dict[str, Any]:
    normalized_policy = validate_dedicated_redis_policy(policy)
    if not isinstance(value, Mapping):
        raise RedisHotCacheError("entry_invalid", "cache entry must be an object")
    entry = _canonical_copy(value, code="entry_invalid")
    required = {
        "schema_version",
        "cache_key",
        "query_sha256",
        "source_result_sha256",
        "source_snapshot_id_sha256",
        "snapshot_sha256",
        "ranking_sha256",
        "eligibility_sha256",
        "card_retraction_sha256",
        "identity_ids",
        "identity_count",
        "priority_basis_points",
        "measured_at",
        "expires_at",
        "ttl_seconds",
        "policy_sha256",
        "instance_epoch_sha256",
        "authority",
        "entry_sha256",
    }
    if set(entry) != required or entry.get("schema_version") != ENTRY_SCHEMA:
        raise RedisHotCacheError("entry_invalid", "cache entry fields are not closed")
    cache_key, query_sha256 = _cache_key(entry.get("cache_key"))
    del cache_key
    digests = (
        "source_result_sha256",
        "source_snapshot_id_sha256",
        "snapshot_sha256",
        "ranking_sha256",
        "eligibility_sha256",
        "card_retraction_sha256",
        "instance_epoch_sha256",
    )
    for field in digests:
        _require_digest(entry.get(field), field)
    identities = entry.get("identity_ids")
    if (
        not isinstance(identities, list)
        or len(identities) > normalized_policy["values"]["max_identity_count"]
        or entry.get("identity_count") != len(identities)
        or len(set(identities)) != len(identities)
        or any(
            not isinstance(identity, str) or _OPAQUE_HAPA_ID.fullmatch(identity) is None
            for identity in identities
        )
    ):
        raise RedisHotCacheError("entry_invalid", "cache identities are invalid")
    ttl = _require_int(
        entry.get("ttl_seconds"),
        "ttl_seconds",
        1,
        normalized_policy["values"]["max_ttl_seconds"],
    )
    measured = _parse_utc(entry.get("measured_at"), "measured_at")
    expires = _parse_utc(entry.get("expires_at"), "expires_at")
    authority = entry.get("authority")
    basis = {key: item for key, item in entry.items() if key != "entry_sha256"}
    if (
        entry.get("query_sha256") != query_sha256
        or entry.get("policy_sha256") != normalized_policy["policy_sha256"]
        or expires - measured != _datetime.timedelta(seconds=ttl)
        or entry.get("entry_sha256") != _digest_json(basis)
        or authority
        != {
            "canonical_store": "hapa_language_sqlite",
            "role": "rebuildable_opaque_identity_hint_only",
            "authoritative_hydration_required": True,
            "contains_raw_learner_private_or_corpus_content": False,
        }
    ):
        raise RedisHotCacheError("entry_invalid", "cache entry binding is invalid")
    _require_int(
        entry.get("priority_basis_points"), "priority_basis_points", 0, 10_000
    )
    raw = canonical_json(entry).encode("utf-8")
    if len(raw) > normalized_policy["values"]["max_value_bytes"]:
        raise RedisHotCacheError("entry_unbounded", "cache entry exceeds its value ceiling")
    return entry


def _normalize_loopback_endpoint(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise RedisHotCacheError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise RedisHotCacheError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        ) from None
    if (
        parsed.scheme != "redis"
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
        raise RedisHotCacheError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        )
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return "redis://%s:%d" % (host, port)


def _validate_credential(value: Any) -> Optional[str]:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or any(ord(character) < 33 or ord(character) > 126 for character in value)
    ):
        raise RedisHotCacheError("credential_invalid", "Redis credential is invalid")
    return value


def _validate_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RedisHotCacheError("timeout_invalid", "Redis timeout is invalid")
    result = float(value)
    if not math.isfinite(result) or result <= 0 or result > MAX_TRANSPORT_SECONDS:
        raise RedisHotCacheError("timeout_invalid", "Redis timeout is invalid")
    return result


def _reject_duplicate_members(pairs: Sequence[Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_nonfinite(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


class RedisHotCacheAdapter:
    """One-shot adapter over an injected atomic Redis operation transport."""

    def __init__(
        self,
        *,
        endpoint: str,
        transport: RedisHotCacheTransport,
        instance_epoch_sha256: str,
        credential: Optional[str] = None,
        policy: Optional[Mapping[str, Any]] = None,
        timeout_seconds: float = 1.0,
    ) -> None:
        self._endpoint = _normalize_loopback_endpoint(endpoint)
        if not callable(transport):
            raise RedisHotCacheError("transport_invalid", "Redis transport must be injected")
        self._transport = transport
        self._instance_epoch_sha256 = _require_digest(
            instance_epoch_sha256, "instance_epoch_sha256"
        )
        self._credential = _validate_credential(credential)
        self._policy = validate_dedicated_redis_policy(
            build_dedicated_redis_policy() if policy is None else policy
        )
        self._timeout_seconds = _validate_timeout(timeout_seconds)

    def __repr__(self) -> str:
        return (
            "RedisHotCacheAdapter(endpoint=%r, policy_sha256=%r, credential=<redacted>)"
            % (self._endpoint, self._policy["policy_sha256"])
        )

    @property
    def policy(self) -> Dict[str, Any]:
        return _canonical_copy(self._policy)

    def _request(self, action: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
        basis = {
            "schema_version": OPERATION_SCHEMA,
            "action": action,
            "namespace": self._policy["namespace"],
            "policy_sha256": self._policy["policy_sha256"],
            "instance_epoch_sha256": self._instance_epoch_sha256,
            "payload": _canonical_copy(payload),
            "atomicity": "single_server_operation_required",
            "automatic_retry": False,
        }
        return {**basis, "request_sha256": _digest_json(basis)}

    def _exchange(
        self, request: Mapping[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        raw_request = canonical_json(request).encode("utf-8")
        if len(raw_request) > self._policy["transport"]["max_request_bytes"]:
            return None, "request_unbounded"
        try:
            raw_response = self._transport(
                self._endpoint,
                raw_request,
                self._timeout_seconds,
                self._credential,
            )
        except Exception:
            # Never retain or render the exception: an injected transport may
            # have included a credential in it.
            return None, "transport_exception"
        if (
            not isinstance(raw_response, bytes)
            or not raw_response
            or len(raw_response) > self._policy["transport"]["max_response_bytes"]
        ):
            return None, "response_unbounded_or_invalid"
        try:
            decoded = raw_response.decode("utf-8", errors="strict")
            response = json.loads(
                decoded,
                object_pairs_hook=_reject_duplicate_members,
                parse_constant=_reject_nonfinite,
            )
        except (UnicodeDecodeError, ValueError, TypeError):
            return None, "response_malformed"
        fields = {
            "schema_version",
            "request_sha256",
            "instance_epoch_sha256",
            "state",
            "key_count",
            "entry",
            "entry_sha256",
        }
        if (
            not isinstance(response, Mapping)
            or set(response) != fields
            or response.get("schema_version") != TRANSPORT_RESPONSE_SCHEMA
            or response.get("request_sha256") != request.get("request_sha256")
            or response.get("state") not in _TRANSPORT_STATES
        ):
            return None, "response_contract_invalid"
        key_count = response.get("key_count")
        if (
            isinstance(key_count, bool)
            or not isinstance(key_count, int)
            or key_count < 0
            or key_count > self._policy["values"]["max_key_count"]
        ):
            return None, "cardinality_contract_invalid"
        entry = response.get("entry")
        entry_sha256 = response.get("entry_sha256")
        if entry is None:
            if entry_sha256 is not None and _require_digest_safe(entry_sha256) is None:
                return None, "response_contract_invalid"
        elif not isinstance(entry, Mapping) or _require_digest_safe(entry_sha256) is None:
            return None, "response_contract_invalid"
        return dict(response), "ok"

    def _base_result(
        self,
        operation: str,
        state: str,
        reason: str,
        request: Mapping[str, Any],
        *,
        key_count: Optional[int],
    ) -> Dict[str, Any]:
        return {
            "schema_version": RESULT_SCHEMA,
            "operation": operation,
            "state": state,
            "reason": reason,
            "request_sha256": request["request_sha256"],
            "key_count": key_count,
            "one_shot_transport_calls": 1,
            "automatic_retry_attempted": False,
            "cache_authoritative": False,
            "authoritative_store": "hapa_language_sqlite",
        }

    def store_entry(self, entry: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = validate_redis_hot_cache_entry(entry, policy=self._policy)
        if normalized["instance_epoch_sha256"] != self._instance_epoch_sha256:
            raise RedisHotCacheError("epoch_invalid", "cache entry belongs to another epoch")
        request = self._request(
            "put",
            {
                "cache_key": normalized["cache_key"],
                "entry": normalized,
                "ttl_seconds": normalized["ttl_seconds"],
                "priority_basis_points": normalized["priority_basis_points"],
                "atomic_cardinality_limit": self._policy["values"]["max_key_count"],
                "deterministic_eviction_order": self._policy["eviction"]["order"],
                "cleanup_expired_before_admission": True,
                "stream_max_entries": self._policy["streams"]["max_entries_each"],
                "stream_max_age_seconds": self._policy["streams"]["max_age_seconds"],
            },
        )
        response, reason = self._exchange(request)
        if response is None:
            return self._base_result(
                "store", "unavailable", reason, request, key_count=None
            )
        if response["instance_epoch_sha256"] != self._instance_epoch_sha256:
            return self._base_result(
                "store", "restart_detected", "instance_epoch_changed", request,
                key_count=response["key_count"],
            )
        state = response["state"]
        if state == "oom":
            if response["entry"] is not None or response["entry_sha256"] is not None:
                return self._base_result(
                    "store", "unavailable", "response_binding_invalid", request,
                    key_count=response["key_count"],
                )
            return self._base_result(
                "store", "unavailable", "redis_oom", request,
                key_count=response["key_count"],
            )
        if state not in {"stored", "evicted", "cardinality_rejected", "unavailable"}:
            return self._base_result(
                "store", "unavailable", "response_state_invalid", request,
                key_count=response["key_count"],
            )
        expected_entry_sha256 = (
            normalized["entry_sha256"] if state in {"stored", "evicted"} else None
        )
        if response["entry"] is not None or response["entry_sha256"] != expected_entry_sha256:
            return self._base_result(
                "store", "unavailable", "response_binding_invalid", request,
                key_count=response["key_count"],
            )
        result = self._base_result(
            "store",
            state,
            "stored_after_deterministic_eviction" if state == "evicted" else state,
            request,
            key_count=response["key_count"],
        )
        result["entry_sha256"] = expected_entry_sha256
        return result

    def store_hot_record(
        self,
        hot_record: Mapping[str, Any],
        *,
        snapshot_sha256: str,
        ranking_sha256: str,
        eligibility_sha256: str,
        card_retraction_sha256: str,
        priority_basis_points: int = 5000,
    ) -> Dict[str, Any]:
        entry = build_redis_hot_cache_entry(
            hot_record,
            policy=self._policy,
            instance_epoch_sha256=self._instance_epoch_sha256,
            snapshot_sha256=snapshot_sha256,
            ranking_sha256=ranking_sha256,
            eligibility_sha256=eligibility_sha256,
            card_retraction_sha256=card_retraction_sha256,
            priority_basis_points=priority_basis_points,
        )
        return self.store_entry(entry)

    def lookup(
        self,
        cache_key: str,
        *,
        snapshot_sha256: str,
        ranking_sha256: str,
        eligibility_sha256: str,
        card_retraction_sha256: str,
        measured_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        normalized_key, _query_sha256 = _cache_key(cache_key)
        binding = _bindings(
            snapshot_sha256=snapshot_sha256,
            ranking_sha256=ranking_sha256,
            eligibility_sha256=eligibility_sha256,
            card_retraction_sha256=card_retraction_sha256,
        )
        observed = utc_now() if measured_at is None else measured_at
        now = _parse_utc(observed, "measured_at")
        request = self._request("get", {"cache_key": normalized_key})
        response, reason = self._exchange(request)
        if response is None:
            return self._lookup_result(
                "unavailable", reason, request, key_count=None, entry=None
            )
        if response["instance_epoch_sha256"] != self._instance_epoch_sha256:
            return self._lookup_result(
                "restart_detected", "instance_epoch_changed", request,
                key_count=response["key_count"], entry=None,
            )
        state = response["state"]
        if state in {"miss", "evicted", "unavailable", "oom"}:
            if response["entry"] is not None or response["entry_sha256"] is not None:
                return self._lookup_result(
                    "unavailable", "response_binding_invalid", request,
                    key_count=response["key_count"], entry=None,
                )
            return self._lookup_result(
                "unavailable" if state == "oom" else state,
                "redis_oom" if state == "oom" else state,
                request,
                key_count=response["key_count"],
                entry=None,
            )
        if state != "hit":
            return self._lookup_result(
                "unavailable", "response_state_invalid", request,
                key_count=response["key_count"], entry=None,
            )
        try:
            entry = validate_redis_hot_cache_entry(
                response["entry"], policy=self._policy
            )
        except RedisHotCacheError:
            return self._lookup_result(
                "stale", "entry_invalid", request,
                key_count=response["key_count"], entry=None,
            )
        if response["entry_sha256"] != entry["entry_sha256"]:
            return self._lookup_result(
                "stale", "entry_digest_mismatch", request,
                key_count=response["key_count"], entry=None,
            )
        if entry["cache_key"] != normalized_key:
            return self._lookup_result(
                "stale", "cache_key_mismatch", request,
                key_count=response["key_count"], entry=None,
            )
        if entry["instance_epoch_sha256"] != self._instance_epoch_sha256:
            return self._lookup_result(
                "restart_detected", "entry_epoch_changed", request,
                key_count=response["key_count"], entry=None,
            )
        if now >= _parse_utc(entry["expires_at"], "expires_at"):
            return self._lookup_result(
                "stale", "ttl_expired", request,
                key_count=response["key_count"], entry=None,
            )
        invalidation_reasons = (
            ("snapshot_sha256", "snapshot_invalidated"),
            ("ranking_sha256", "ranking_invalidated"),
            ("eligibility_sha256", "eligibility_invalidated"),
            ("card_retraction_sha256", "card_retraction_invalidated"),
        )
        for field, invalidation_reason in invalidation_reasons:
            if entry[field] != binding[field]:
                return self._lookup_result(
                    "stale", invalidation_reason, request,
                    key_count=response["key_count"], entry=None,
                )
        return self._lookup_result(
            "hit", "structurally_valid_untrusted_identity_hint", request,
            key_count=response["key_count"], entry=entry,
        )

    def _lookup_result(
        self,
        state: str,
        reason: str,
        request: Mapping[str, Any],
        *,
        key_count: Optional[int],
        entry: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        result = self._base_result(
            "lookup", state, reason, request, key_count=key_count
        )
        result["authoritative_hydration_required"] = True
        result["identity_hints_authoritatively_validated"] = False
        result["identity_hints"] = (
            [] if entry is None else list(entry["identity_ids"])
        )
        result["entry_sha256"] = None if entry is None else entry["entry_sha256"]
        result["source_result_sha256"] = (
            None if entry is None else entry["source_result_sha256"]
        )
        return result

    def resolve(
        self,
        cache_key: str,
        *,
        authoritative_loader: AuthoritativeLoader,
        snapshot_sha256: str,
        ranking_sha256: str,
        eligibility_sha256: str,
        card_retraction_sha256: str,
        measured_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resolve through SQLite for every cache state, including a hit."""

        if not callable(authoritative_loader):
            raise RedisHotCacheError(
                "loader_invalid", "authoritative SQLite loader must be callable"
            )
        normalized_key, query_sha256 = _cache_key(cache_key)
        lookup = self.lookup(
            normalized_key,
            snapshot_sha256=snapshot_sha256,
            ranking_sha256=ranking_sha256,
            eligibility_sha256=eligibility_sha256,
            card_retraction_sha256=card_retraction_sha256,
            measured_at=measured_at,
        )
        hints = tuple(lookup["identity_hints"]) if lookup["state"] == "hit" else ()
        try:
            # Never let Redis select or constrain the authoritative rows.  The
            # loader has no hint parameter and must return an independently
            # evaluated, closed SQLite surface.
            authoritative = authoritative_loader()
        except Exception:
            raise RedisHotCacheError(
                "authoritative_loader_failed", "authoritative SQLite hydration failed"
            ) from None
        surface = validate_authoritative_result_surface(authoritative)
        result = surface["query_result"]
        authoritative_query_sha256 = surface["query_sha256"]
        authoritative_identities = tuple(surface["ordered_identity_ids"])
        if authoritative_query_sha256 != query_sha256:
            raise RedisHotCacheError(
                "authoritative_identity_mismatch", "SQLite result changed query identity"
            )
        cache_state = lookup["state"]
        cache_reason = lookup["reason"]
        identity_hints_validated = False
        if cache_state == "hit":
            if hints != authoritative_identities:
                cache_state = "stale"
                cache_reason = "authoritative_identity_order_mismatch"
            elif lookup["source_result_sha256"] != result["result_sha256"]:
                cache_state = "stale"
                cache_reason = "authoritative_result_changed"
            else:
                identity_hints_validated = True
        basis: Dict[str, Any] = {
            "schema_version": RESOLUTION_SCHEMA,
            "cache_state": cache_state,
            "cache_reason": cache_reason,
            "cache_request_sha256": lookup["request_sha256"],
            "identity_hints_used": False,
            "identity_hints_supplied_to_authoritative_loader": False,
            "identity_hints_validated": identity_hints_validated,
            "identity_hint_count": len(hints),
            "authoritative_identity_count": len(authoritative_identities),
            "authoritative_identity_ids_sha256": surface[
                "ordered_identity_ids_sha256"
            ],
            "result": result,
            "result_sha256": result["result_sha256"],
            "source": "hapa_language_sqlite",
            "authoritative": True,
            "cache_authoritative": False,
            "cache_truth_used": False,
            "authoritative_fallback_performed": cache_state != "hit",
            "network_required_for_truth": False,
        }
        return {**basis, "resolution_sha256": _digest_json(basis)}

    def invalidate(
        self,
        trigger: str,
        replacement_sha256: str,
        *,
        cache_keys: Sequence[str] = (),
    ) -> Dict[str, Any]:
        if trigger not in _INVALIDATION_TRIGGERS:
            raise RedisHotCacheError("trigger_invalid", "cache invalidation trigger is invalid")
        replacement = _require_digest(replacement_sha256, "replacement_sha256")
        if (
            not isinstance(cache_keys, Sequence)
            or isinstance(cache_keys, (str, bytes))
            or len(cache_keys) > MAX_INVALIDATION_KEYS
        ):
            raise RedisHotCacheError(
                "invalidation_unbounded", "cache invalidation key count exceeds its bound"
            )
        normalized_keys = sorted(_cache_key(value)[0] for value in cache_keys)
        if len(set(normalized_keys)) != len(normalized_keys):
            raise RedisHotCacheError(
                "invalidation_duplicate", "cache invalidation keys must be unique"
            )
        request = self._request(
            "invalidate",
            {
                "trigger": trigger,
                "replacement_sha256": replacement,
                "cache_keys": normalized_keys,
                "scope": "matching_generation" if not normalized_keys else "exact_keys",
                "stream_payload": "digests_reason_codes_and_timestamps_only",
                "stream_max_entries": self._policy["streams"]["max_entries_each"],
                "stream_max_age_seconds": self._policy["streams"]["max_age_seconds"],
            },
        )
        response, reason = self._exchange(request)
        if response is None:
            return self._base_result(
                "invalidate", "unavailable", reason, request, key_count=None
            )
        if response["instance_epoch_sha256"] != self._instance_epoch_sha256:
            return self._base_result(
                "invalidate", "restart_detected", "instance_epoch_changed", request,
                key_count=response["key_count"],
            )
        if response["state"] == "oom":
            if response["entry"] is not None or response["entry_sha256"] is not None:
                return self._base_result(
                    "invalidate", "unavailable", "response_binding_invalid", request,
                    key_count=response["key_count"],
                )
            return self._base_result(
                "invalidate", "unavailable", "redis_oom", request,
                key_count=response["key_count"],
            )
        if (
            response["state"] not in {"invalidated", "unavailable"}
            or response["entry"] is not None
            or response["entry_sha256"] is not None
        ):
            return self._base_result(
                "invalidate", "unavailable", "response_binding_invalid", request,
                key_count=response["key_count"],
            )
        return self._base_result(
            "invalidate", response["state"], trigger, request,
            key_count=response["key_count"],
        )

    def acquire_stampede_lock(
        self,
        cache_key: str,
        holder_id: str,
        *,
        ttl_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        normalized_key, query_sha256 = _cache_key(cache_key)
        del normalized_key
        if not isinstance(holder_id, str) or not holder_id or len(holder_id.encode("utf-8")) > 4096:
            raise RedisHotCacheError("holder_invalid", "stampede holder identity is invalid")
        ttl = (
            self._policy["stampede"]["lock_ttl_seconds"]
            if ttl_seconds is None
            else _require_int(
                ttl_seconds,
                "ttl_seconds",
                1,
                self._policy["stampede"]["lock_ttl_seconds"],
            )
        )
        request = self._request(
            "acquire_lock",
            {
                "lock_key": "hapa-language:v1:lock:%s" % query_sha256,
                "holder_sha256": hashlib.sha256(holder_id.encode("utf-8")).hexdigest(),
                "ttl_seconds": ttl,
                "atomic_lock_limit": self._policy["stampede"]["max_lock_count"],
                "wait_budget_ms": 0,
                "attempt_count": 1,
            },
        )
        return self._lock_result(request, {"lock_acquired", "lock_contended", "cardinality_rejected"})

    def release_stampede_lock(self, cache_key: str, holder_id: str) -> Dict[str, Any]:
        _normalized_key, query_sha256 = _cache_key(cache_key)
        if not isinstance(holder_id, str) or not holder_id or len(holder_id.encode("utf-8")) > 4096:
            raise RedisHotCacheError("holder_invalid", "stampede holder identity is invalid")
        request = self._request(
            "release_lock",
            {
                "lock_key": "hapa-language:v1:lock:%s" % query_sha256,
                "holder_sha256": hashlib.sha256(holder_id.encode("utf-8")).hexdigest(),
                "compare_and_delete": True,
                "attempt_count": 1,
            },
        )
        return self._lock_result(request, {"lock_released", "lock_not_owned"})

    def _lock_result(self, request: Mapping[str, Any], allowed: set) -> Dict[str, Any]:
        response, reason = self._exchange(request)
        if response is None:
            return self._base_result("lock", "unavailable", reason, request, key_count=None)
        if response["instance_epoch_sha256"] != self._instance_epoch_sha256:
            return self._base_result(
                "lock", "restart_detected", "instance_epoch_changed", request,
                key_count=response["key_count"],
            )
        if response["state"] == "oom":
            if response["entry"] is not None or response["entry_sha256"] is not None:
                return self._base_result(
                    "lock", "unavailable", "response_binding_invalid", request,
                    key_count=response["key_count"],
                )
            return self._base_result(
                "lock", "unavailable", "redis_oom", request,
                key_count=response["key_count"],
            )
        if (
            response["state"] not in allowed | {"unavailable"}
            or response["entry"] is not None
            or response["entry_sha256"] is not None
        ):
            return self._base_result(
                "lock", "unavailable", "response_binding_invalid", request,
                key_count=response["key_count"],
            )
        return self._base_result(
            "lock", response["state"], response["state"], request,
            key_count=response["key_count"],
        )


def _require_digest_safe(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _validate_authoritative_result(
    value: Any,
) -> Tuple[Dict[str, Any], str, Tuple[str, ...]]:
    if not isinstance(value, Mapping):
        raise RedisHotCacheError(
            "authoritative_result_invalid", "SQLite result must be an object"
        )
    result = _canonical_copy(value, code="authoritative_result_invalid")
    required = {
        "schema",
        "snapshot_id",
        "snapshot_kind",
        "query",
        "items",
        "next_cursor",
        "count",
        "bounded",
        "network_required",
        "truth_boundary",
        "lexical_equivalence_claimed",
        "accepted_for_teaching",
        "result_sha256",
    }
    items = result.get("items")
    query = result.get("query")
    if (
        set(result) != required
        or result.get("schema") != "hapa.language.wikidict-query-result.v1"
        or not isinstance(items, list)
        or len(items) > MAX_HOT_ITEMS
        or result.get("count") != len(items)
        or not isinstance(query, Mapping)
        or result.get("bounded") is not True
        or result.get("network_required") is not False
        or result.get("lexical_equivalence_claimed") is not False
        or result.get("accepted_for_teaching") is not False
    ):
        raise RedisHotCacheError(
            "authoritative_result_invalid", "SQLite result failed the bounded query contract"
        )
    if len(canonical_json(result).encode("utf-8")) > MAX_HOT_BYTES:
        raise RedisHotCacheError(
            "authoritative_result_invalid", "SQLite result exceeds its byte ceiling"
        )
    basis = {key: item for key, item in result.items() if key != "result_sha256"}
    if result.get("result_sha256") != _digest_json(basis):
        raise RedisHotCacheError(
            "authoritative_result_invalid", "SQLite result digest does not verify"
        )
    snapshot_id = result.get("snapshot_id")
    snapshot_kind = result.get("snapshot_kind")
    if (
        not isinstance(snapshot_id, str)
        or not snapshot_id
        or not isinstance(snapshot_kind, str)
        or not snapshot_kind
    ):
        raise RedisHotCacheError(
            "authoritative_result_invalid", "SQLite result snapshot binding is invalid"
        )
    query_sha256 = _digest_json(
        {"snapshot_id": snapshot_id, "snapshot_kind": snapshot_kind, "query": query}
    )
    ordered_identities = []
    seen = set()
    for item in items:
        identity = item.get("identity") if isinstance(item, Mapping) else None
        if not isinstance(identity, str) or _OPAQUE_HAPA_ID.fullmatch(identity) is None:
            raise RedisHotCacheError(
                "authoritative_result_invalid",
                "SQLite result identities must be opaque digest-bound Hapa identifiers",
            )
        if identity in seen:
            raise RedisHotCacheError(
                "authoritative_result_invalid", "SQLite result identities repeat"
            )
        seen.add(identity)
        ordered_identities.append(identity)
    return result, query_sha256, tuple(ordered_identities)


def build_authoritative_result_surface(
    query_result: Mapping[str, Any],
) -> Dict[str, Any]:
    """Close an independently evaluated SQLite query result for resolution.

    This function does not accept cache identities.  Callers must execute the
    canonical SQLite query first and pass its complete result here.
    """

    result, query_sha256, ordered_identities = _validate_authoritative_result(
        query_result
    )
    basis: Dict[str, Any] = {
        "schema_version": AUTHORITATIVE_RESULT_SCHEMA,
        "query_result": result,
        "query_sha256": query_sha256,
        "ordered_identity_ids": list(ordered_identities),
        "ordered_identity_ids_sha256": _digest_json(list(ordered_identities)),
        "validation": {
            "authority": "hapa_language_sqlite",
            "query_evaluated_without_cache_identity_hints": True,
            "ordered_identities_derived_from_authoritative_rows": True,
            "cache_can_select_returned_rows": False,
        },
    }
    return {**basis, "surface_sha256": _digest_json(basis)}


def validate_authoritative_result_surface(value: Any) -> Dict[str, Any]:
    """Validate the closed SQLite result and its independent identity order."""

    if not isinstance(value, Mapping):
        raise RedisHotCacheError(
            "authoritative_surface_invalid", "SQLite result surface must be an object"
        )
    surface = _canonical_copy(value, code="authoritative_surface_invalid")
    required = {
        "schema_version",
        "query_result",
        "query_sha256",
        "ordered_identity_ids",
        "ordered_identity_ids_sha256",
        "validation",
        "surface_sha256",
    }
    if set(surface) != required or surface.get("schema_version") != AUTHORITATIVE_RESULT_SCHEMA:
        raise RedisHotCacheError(
            "authoritative_surface_invalid", "SQLite result surface is not closed"
        )
    try:
        expected = build_authoritative_result_surface(surface.get("query_result"))
    except RedisHotCacheError:
        raise RedisHotCacheError(
            "authoritative_surface_invalid", "SQLite result surface does not validate"
        ) from None
    if canonical_json(surface) != canonical_json(expected):
        raise RedisHotCacheError(
            "authoritative_surface_invalid",
            "SQLite result surface identity order or digest does not validate",
        )
    return surface


__all__ = [
    "AUTHORITATIVE_RESULT_SCHEMA",
    "DEFAULT_LOCK_TTL_SECONDS",
    "DEFAULT_MAX_KEY_COUNT",
    "DEFAULT_MAX_MEMORY_BYTES",
    "DEFAULT_MAX_VALUE_BYTES",
    "DEFAULT_STREAM_MAX_ENTRIES",
    "DEFAULT_STREAM_RETENTION_SECONDS",
    "DEFAULT_TTL_SECONDS",
    "ENTRY_SCHEMA",
    "MAX_INVALIDATION_KEYS",
    "OPERATION_SCHEMA",
    "POLICY_SCHEMA",
    "RESOLUTION_SCHEMA",
    "RESULT_SCHEMA",
    "TRANSPORT_RESPONSE_SCHEMA",
    "RedisHotCacheAdapter",
    "RedisHotCacheError",
    "build_authoritative_result_surface",
    "build_dedicated_redis_policy",
    "build_redis_hot_cache_entry",
    "validate_dedicated_redis_policy",
    "validate_authoritative_result_surface",
    "validate_redis_hot_cache_entry",
]
