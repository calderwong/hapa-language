"""Literal-loopback Redis runtime for the non-authoritative hot cache.

This module is the production socket boundary for :mod:`redis_hot_cache`.  It
does not discover, install, start, or configure Redis.  An operator must point
it at a dedicated, already-configured literal-loopback instance.  A read-only
preflight verifies that instance against the committed cache policy before an
adapter can be created.

Every cache action is one RESP ``EVAL`` command executing a bounded Lua
operation.  Redis remains a disposable identity-hint projection: failures,
expiry, eviction, restart, malformed values, and OOM outcomes all return to the
authoritative SQLite path in ``RedisHotCacheAdapter.resolve``.
"""

from __future__ import annotations

import datetime as _datetime
import hashlib
import hmac
import json
import math
import re
import socket
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .events import canonical_json, utc_now
from .redis_hot_cache import (
    MAX_INVALIDATION_KEYS,
    OPERATION_SCHEMA,
    TRANSPORT_RESPONSE_SCHEMA,
    RedisHotCacheAdapter,
    RedisHotCacheError,
    build_dedicated_redis_policy,
    validate_dedicated_redis_policy,
    validate_redis_hot_cache_entry,
)


PREFLIGHT_SCHEMA = "hapa.language.redis-runtime-preflight.v1"
DEFAULT_REQUIRED_REDIS_MAJOR = 8
DEFAULT_PREFLIGHT_TTL_SECONDS = 60
MAX_PREFLIGHT_TTL_SECONDS = 300
MAX_RESP_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_RESP_ARGUMENT_BYTES = 2 * 1024 * 1024
MAX_RESP_ARRAY_ITEMS = 4096
MAX_RESP_DEPTH = 16

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]{1,32})?$")
_CACHE_KEY = re.compile(r"^hapa-language:v1:query:[0-9a-f]{64}$")
_LOCK_KEY = re.compile(r"^hapa-language:v1:lock:[0-9a-f]{64}$")
_ALLOWED_ACTIONS = frozenset(
    {"put", "get", "invalidate", "acquire_lock", "release_lock"}
)
_ALLOWED_BIND_HOSTS = frozenset({"127.0.0.1", "::1"})
_INVALIDATION_TRIGGERS = frozenset(
    {"snapshot", "ranking", "eligibility", "card_retraction"}
)
_KNOWN_MAXMEMORY_POLICIES = frozenset(
    {
        "noeviction",
        "allkeys-lru",
        "allkeys-lfu",
        "allkeys-random",
        "volatile-lru",
        "volatile-lfu",
        "volatile-random",
        "volatile-ttl",
    }
)


class RedisRuntimeError(RuntimeError):
    """A typed runtime failure whose message contains no remote or secret text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RedisRespServerError(RedisRuntimeError):
    """A sanitized RESP error returned by Redis."""


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _epoch_sha256(run_id: str) -> str:
    return hashlib.sha256(
        ("hapa-language:redis-instance-run-id:v1:" + run_id).encode("ascii")
    ).hexdigest()


def _normalize_endpoint(value: Any) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise RedisRuntimeError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise RedisRuntimeError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        ) from None
    if (
        parsed.scheme != "redis"
        or parsed.hostname not in _ALLOWED_BIND_HOSTS
        or port is None
        or port < 1
        or port > 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise RedisRuntimeError(
            "endpoint_invalid", "Redis endpoint must be a literal loopback origin"
        )
    host = "[::1]" if parsed.hostname == "::1" else "127.0.0.1"
    return "redis://%s:%d" % (host, port)


def _endpoint_host_port(endpoint: str) -> Tuple[str, int]:
    parsed = urlsplit(_normalize_endpoint(endpoint))
    assert parsed.hostname is not None and parsed.port is not None
    return parsed.hostname, parsed.port


def _validate_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RedisRuntimeError("timeout_invalid", "Redis timeout is invalid")
    result = float(value)
    if not math.isfinite(result) or result <= 0 or result > 5.0:
        raise RedisRuntimeError("timeout_invalid", "Redis timeout is invalid")
    return result


def _validate_credential(value: Any) -> Optional[str]:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or any(ord(character) < 33 or ord(character) > 126 for character in value)
    ):
        raise RedisRuntimeError("credential_invalid", "Redis credential is invalid")
    return value


def _parse_utc(value: Any, field: str) -> _datetime.datetime:
    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 64:
        raise RedisRuntimeError("timestamp_invalid", "%s must be bounded UTC" % field)
    try:
        parsed = _datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise RedisRuntimeError(
            "timestamp_invalid", "%s must be ISO-8601 UTC" % field
        ) from None
    if parsed.tzinfo != _datetime.timezone.utc:
        raise RedisRuntimeError("timestamp_invalid", "%s must be UTC" % field)
    return parsed


def _format_utc(value: _datetime.datetime) -> str:
    return value.astimezone(_datetime.timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")


def _safe_server_error(raw: bytes) -> RedisRespServerError:
    # Redis error bodies can contain command arguments.  Inspect only enough to
    # assign a safe code and never preserve or render the remote text.
    upper = raw[:256].upper()
    if b"OOM" in upper or b"MAXMEMORY" in upper:
        return RedisRespServerError("redis_oom", "Redis refused a bounded cache write")
    if b"NOAUTH" in upper or b"WRONGPASS" in upper:
        return RedisRespServerError(
            "redis_auth_failed", "Redis authentication was not accepted"
        )
    return RedisRespServerError(
        "redis_command_failed", "Redis did not accept the bounded command"
    )


def _encode_resp_command(arguments: Sequence[Any]) -> bytes:
    if (
        not isinstance(arguments, Sequence)
        or isinstance(arguments, (str, bytes))
        or not arguments
        or len(arguments) > MAX_RESP_ARRAY_ITEMS
    ):
        raise RedisRuntimeError("resp_request_invalid", "RESP command is not bounded")
    encoded: List[bytes] = []
    total = 0
    for argument in arguments:
        if isinstance(argument, bytes):
            raw = argument
        elif isinstance(argument, str):
            raw = argument.encode("utf-8")
        elif isinstance(argument, int) and not isinstance(argument, bool):
            raw = str(argument).encode("ascii")
        else:
            raise RedisRuntimeError(
                "resp_request_invalid", "RESP argument type is not supported"
            )
        if len(raw) > MAX_RESP_ARGUMENT_BYTES:
            raise RedisRuntimeError("resp_request_invalid", "RESP argument is unbounded")
        encoded.append(raw)
        total += len(raw) + 32
    if total > 4 * 1024 * 1024:
        raise RedisRuntimeError("resp_request_invalid", "RESP command is unbounded")
    pieces = [("*%d\r\n" % len(encoded)).encode("ascii")]
    for raw in encoded:
        pieces.extend(
            [("$%d\r\n" % len(raw)).encode("ascii"), raw, b"\r\n"]
        )
    return b"".join(pieces)


class _RespConnection:
    """Small RESP2 connection with strict response byte/depth bounds."""

    def __init__(self, sock: socket.socket) -> None:
        self._socket = sock
        self._buffer = bytearray()
        self._response_bytes = 0

    def __enter__(self) -> "_RespConnection":
        return self

    def __exit__(self, _type: Any, _value: Any, _traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._socket.close()
        except OSError:
            pass

    def command(self, *arguments: Any) -> Any:
        request = _encode_resp_command(arguments)
        self._response_bytes = 0
        try:
            self._socket.sendall(request)
            return self._read_value(0)
        except RedisRuntimeError:
            raise
        except (OSError, TimeoutError):
            raise RedisRuntimeError(
                "transport_unavailable", "Redis loopback transport is unavailable"
            ) from None

    def _fill(self, minimum: int) -> None:
        while len(self._buffer) < minimum:
            try:
                chunk = self._socket.recv(min(65536, MAX_RESP_RESPONSE_BYTES + 1))
            except (OSError, TimeoutError):
                raise RedisRuntimeError(
                    "transport_unavailable", "Redis loopback transport is unavailable"
                ) from None
            if not chunk:
                raise RedisRuntimeError(
                    "resp_response_invalid", "Redis closed an incomplete response"
                )
            self._buffer.extend(chunk)
            self._response_bytes += len(chunk)
            if self._response_bytes > MAX_RESP_RESPONSE_BYTES:
                raise RedisRuntimeError(
                    "resp_response_unbounded", "Redis response exceeded its byte ceiling"
                )

    def _read_exact(self, size: int) -> bytes:
        if size < 0 or size > MAX_RESP_RESPONSE_BYTES:
            raise RedisRuntimeError(
                "resp_response_unbounded", "Redis bulk response is unbounded"
            )
        self._fill(size)
        result = bytes(self._buffer[:size])
        del self._buffer[:size]
        return result

    def _readline(self) -> bytes:
        while True:
            marker = self._buffer.find(b"\r\n")
            if marker >= 0:
                if marker > 65536:
                    raise RedisRuntimeError(
                        "resp_response_unbounded", "Redis response line is unbounded"
                    )
                result = bytes(self._buffer[:marker])
                del self._buffer[: marker + 2]
                return result
            self._fill(len(self._buffer) + 1)

    def _read_value(self, depth: int) -> Any:
        if depth > MAX_RESP_DEPTH:
            raise RedisRuntimeError(
                "resp_response_unbounded", "Redis response nesting is unbounded"
            )
        prefix = self._read_exact(1)
        if prefix == b"+":
            return self._readline()
        if prefix == b"-":
            raise _safe_server_error(self._readline())
        if prefix == b":":
            try:
                return int(self._readline().decode("ascii"))
            except (UnicodeDecodeError, ValueError):
                raise RedisRuntimeError(
                    "resp_response_invalid", "Redis integer response is invalid"
                ) from None
        if prefix == b"$":
            try:
                size = int(self._readline().decode("ascii"))
            except (UnicodeDecodeError, ValueError):
                raise RedisRuntimeError(
                    "resp_response_invalid", "Redis bulk length is invalid"
                ) from None
            if size == -1:
                return None
            raw = self._read_exact(size)
            if self._read_exact(2) != b"\r\n":
                raise RedisRuntimeError(
                    "resp_response_invalid", "Redis bulk terminator is invalid"
                )
            return raw
        if prefix == b"*":
            try:
                count = int(self._readline().decode("ascii"))
            except (UnicodeDecodeError, ValueError):
                raise RedisRuntimeError(
                    "resp_response_invalid", "Redis array length is invalid"
                ) from None
            if count == -1:
                return None
            if count < 0 or count > MAX_RESP_ARRAY_ITEMS:
                raise RedisRuntimeError(
                    "resp_response_unbounded", "Redis array response is unbounded"
                )
            return [self._read_value(depth + 1) for _ in range(count)]
        raise RedisRuntimeError(
            "resp_response_invalid", "Redis response type is not supported"
        )


ConnectionFactory = Callable[[str, float, Optional[str]], Any]


def _open_resp_connection(
    endpoint: str, timeout_seconds: float, credential: Optional[str]
) -> _RespConnection:
    normalized = _normalize_endpoint(endpoint)
    timeout = _validate_timeout(timeout_seconds)
    secret = _validate_credential(credential)
    host, port = _endpoint_host_port(normalized)
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        address: Any = (host, port, 0, 0) if family == socket.AF_INET6 else (host, port)
        sock.connect(address)
        connection = _RespConnection(sock)
        if secret is not None:
            response = connection.command("AUTH", secret)
            if response != b"OK":
                connection.close()
                raise RedisRuntimeError(
                    "redis_auth_failed", "Redis authentication was not accepted"
                )
        return connection
    except RedisRuntimeError:
        sock.close()
        raise
    except (OSError, TimeoutError):
        sock.close()
        raise RedisRuntimeError(
            "transport_unavailable", "Redis loopback transport is unavailable"
        ) from None


def _decode_ascii(value: Any, field: str, maximum: int = 256) -> str:
    if not isinstance(value, bytes) or not value or len(value) > maximum:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis %s response is invalid" % field
        )
    try:
        return value.decode("ascii", errors="strict")
    except UnicodeDecodeError:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis %s response is invalid" % field
        ) from None


def _info_map(value: Any) -> Dict[str, str]:
    if not isinstance(value, bytes) or not value or len(value) > 1024 * 1024:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis INFO response is invalid"
        )
    try:
        text = value.decode("ascii", errors="strict")
    except UnicodeDecodeError:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis INFO response is invalid"
        ) from None
    result: Dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, item = line.split(":", 1)
        if re.fullmatch(r"[a-z_]{1,64}", key) is not None and len(item) <= 256:
            result[key] = item
    return result


def _config_value(connection: Any, name: str) -> str:
    raw = connection.command("CONFIG", "GET", name)
    if not isinstance(raw, list) or len(raw) != 2:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis CONFIG response is invalid"
        )
    returned = _decode_ascii(raw[0], "CONFIG name", maximum=64)
    if returned != name:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis CONFIG response is invalid"
        )
    if not isinstance(raw[1], bytes) or len(raw[1]) > 4096:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis CONFIG value is invalid"
        )
    try:
        return raw[1].decode("ascii", errors="strict")
    except UnicodeDecodeError:
        raise RedisRuntimeError(
            "preflight_response_invalid", "Redis CONFIG value is invalid"
        ) from None


def _observed_bind_hosts(raw: str) -> Tuple[List[str], bool]:
    tokens = raw.split()
    observed: List[str] = []
    valid = bool(tokens)
    for token in tokens:
        normalized = token[1:] if token.startswith("-") else token
        if normalized not in _ALLOWED_BIND_HOSTS:
            valid = False
            continue
        if normalized not in observed:
            observed.append(normalized)
    return sorted(observed), valid


def _safe_int(raw: str, minimum: int, maximum: int) -> Optional[int]:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if minimum <= value <= maximum else None


def _make_check_map(
    endpoint: str,
    requirements: Mapping[str, Any],
    observation: Mapping[str, Any],
) -> Dict[str, bool]:
    endpoint_host, _port = _endpoint_host_port(endpoint)
    required_version = requirements["redis_version"]
    observed_version = observation["redis_version"]
    return {
        "redis_version_syntax_valid": observed_version is not None,
        "redis_major_exact": observation["redis_major"]
        == requirements["redis_major"],
        "redis_version_exact_when_pinned": required_version is None
        or observed_version == required_version,
        "standalone_server": observation["server_mode"] == "standalone",
        "instance_epoch_available": observation["instance_epoch_sha256"] is not None,
        "bind_configuration_loopback_only": observation[
            "bind_configuration_valid"
        ]
        is True,
        "endpoint_host_is_bound": endpoint_host in observation["bind_hosts"],
        "protected_mode_enabled": observation["protected_mode"] is True,
        "maxmemory_exact": observation["max_memory_bytes"]
        == requirements["max_memory_bytes"],
        "maxmemory_policy_exact": observation["maxmemory_policy"]
        == requirements["maxmemory_policy"],
        "single_database_exact": observation["database_count"]
        == requirements["database_count"],
        "appendonly_disabled": observation["appendonly_enabled"] is False,
        "snapshot_schedule_disabled": observation["snapshot_schedule_enabled"]
        is False,
    }


def _validate_observation_shape(value: Any) -> Dict[str, Any]:
    fields = {
        "redis_version",
        "redis_major",
        "server_mode",
        "instance_epoch_sha256",
        "bind_hosts",
        "bind_configuration_valid",
        "protected_mode",
        "max_memory_bytes",
        "maxmemory_policy",
        "database_count",
        "appendonly_enabled",
        "snapshot_schedule_enabled",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight observation is not closed"
        )
    observation = json.loads(canonical_json(value))
    version = observation["redis_version"]
    version_match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    expected_major = int(version_match.group(1)) if version_match is not None else None
    hosts = observation["bind_hosts"]
    epoch = observation["instance_epoch_sha256"]
    memory = observation["max_memory_bytes"]
    databases = observation["database_count"]
    optional_bools = (
        observation["protected_mode"],
        observation["appendonly_enabled"],
    )
    if (
        (version is not None and version_match is None)
        or observation["redis_major"] != expected_major
        or observation["server_mode"] not in {"standalone", "other"}
        or (epoch is not None and (not isinstance(epoch, str) or _DIGEST.fullmatch(epoch) is None))
        or not isinstance(hosts, list)
        or hosts != sorted(set(hosts))
        or any(host not in _ALLOWED_BIND_HOSTS for host in hosts)
        or not isinstance(observation["bind_configuration_valid"], bool)
        or any(item is not None and not isinstance(item, bool) for item in optional_bools)
        or (
            memory is not None
            and (
                isinstance(memory, bool)
                or not isinstance(memory, int)
                or memory < 0
                or memory > 8 * 1024**3
            )
        )
        or observation["maxmemory_policy"]
        not in _KNOWN_MAXMEMORY_POLICIES | {"other"}
        or (
            databases is not None
            and (
                isinstance(databases, bool)
                or not isinstance(databases, int)
                or databases < 1
                or databases > 1024
            )
        )
        or not isinstance(observation["snapshot_schedule_enabled"], bool)
    ):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight observation is invalid"
        )
    return observation


def _build_preflight_receipt(
    *,
    endpoint: str,
    policy: Mapping[str, Any],
    required_redis_major: int,
    required_redis_version: Optional[str],
    observation: Mapping[str, Any],
    measured_at: str,
    expires_at: str,
) -> Dict[str, Any]:
    normalized_policy = validate_dedicated_redis_policy(policy)
    requirements = {
        "redis_major": required_redis_major,
        "redis_version": required_redis_version,
        "literal_bind_hosts": list(
            normalized_policy["deployment"]["literal_bind_hosts"]
        ),
        "protected_mode": True,
        "max_memory_bytes": normalized_policy["deployment"]["max_memory_bytes"],
        "maxmemory_policy": normalized_policy["deployment"][
            "redis_maxmemory_policy"
        ],
        "database_count": normalized_policy["deployment"]["database_count"],
        "persistence": "disabled_rebuildable_cache",
    }
    safe_observation = _validate_observation_shape(observation)
    checks = _make_check_map(endpoint, requirements, safe_observation)
    basis: Dict[str, Any] = {
        "schema_version": PREFLIGHT_SCHEMA,
        "measured_at": measured_at,
        "expires_at": expires_at,
        "endpoint": endpoint,
        "policy_sha256": normalized_policy["policy_sha256"],
        "requirements": requirements,
        "observation": safe_observation,
        "checks": checks,
        "eligible": all(checks.values()),
        "claims": {
            "credential_material_included": False,
            "configuration_changed": False,
            "persistence_enabled_or_required": False,
            "cache_authoritative": False,
            "canonical_store": "hapa_language_sqlite",
            "failure_changes_truth": False,
            "network_scope": "literal_loopback_only",
        },
    }
    return {**basis, "receipt_sha256": _digest_json(basis)}


def observe_dedicated_redis(
    endpoint: str,
    *,
    policy: Optional[Mapping[str, Any]] = None,
    credential: Optional[str] = None,
    timeout_seconds: float = 1.0,
    required_redis_major: int = DEFAULT_REQUIRED_REDIS_MAJOR,
    required_redis_version: Optional[str] = None,
    measured_at: Optional[str] = None,
    preflight_ttl_seconds: int = DEFAULT_PREFLIGHT_TTL_SECONDS,
    connection_factory: ConnectionFactory = _open_resp_connection,
) -> Dict[str, Any]:
    """Observe, but never reconfigure, one dedicated loopback Redis instance."""

    normalized_endpoint = _normalize_endpoint(endpoint)
    normalized_policy = validate_dedicated_redis_policy(
        build_dedicated_redis_policy() if policy is None else policy
    )
    secret = _validate_credential(credential)
    timeout = _validate_timeout(timeout_seconds)
    if (
        isinstance(required_redis_major, bool)
        or not isinstance(required_redis_major, int)
        or required_redis_major < 6
        or required_redis_major > 99
    ):
        raise RedisRuntimeError(
            "redis_version_invalid", "required Redis major is invalid"
        )
    if required_redis_version is not None:
        matched = (
            _VERSION.fullmatch(required_redis_version)
            if isinstance(required_redis_version, str)
            else None
        )
        if matched is None or int(matched.group(1)) != required_redis_major:
            raise RedisRuntimeError(
                "redis_version_invalid", "required Redis version is invalid"
            )
    if (
        isinstance(preflight_ttl_seconds, bool)
        or not isinstance(preflight_ttl_seconds, int)
        or preflight_ttl_seconds < 1
        or preflight_ttl_seconds > MAX_PREFLIGHT_TTL_SECONDS
    ):
        raise RedisRuntimeError(
            "preflight_ttl_invalid", "Redis preflight TTL is invalid"
        )
    measured = utc_now() if measured_at is None else measured_at
    measured_time = _parse_utc(measured, "measured_at")
    expires = _format_utc(
        measured_time + _datetime.timedelta(seconds=preflight_ttl_seconds)
    )

    try:
        connection = connection_factory(normalized_endpoint, timeout, secret)
        with connection:
            info = _info_map(connection.command("INFO", "server"))
            bind_raw = _config_value(connection, "bind")
            protected_raw = _config_value(connection, "protected-mode")
            maxmemory_raw = _config_value(connection, "maxmemory")
            policy_raw = _config_value(connection, "maxmemory-policy")
            databases_raw = _config_value(connection, "databases")
            appendonly_raw = _config_value(connection, "appendonly")
            save_raw = _config_value(connection, "save")
    except RedisRuntimeError:
        raise
    except Exception:
        # Injected connection implementations are untrusted too; never render
        # their exception because it may contain the credential.
        raise RedisRuntimeError(
            "preflight_unavailable", "Redis preflight could not be completed"
        ) from None

    version_raw = info.get("redis_version", "")
    version_match = _VERSION.fullmatch(version_raw)
    redis_version = version_raw if version_match is not None else None
    redis_major = int(version_match.group(1)) if version_match is not None else None
    run_id = info.get("run_id", "")
    bind_hosts, bind_valid = _observed_bind_hosts(bind_raw)
    maxmemory_policy = (
        policy_raw if policy_raw in _KNOWN_MAXMEMORY_POLICIES else "other"
    )
    observation = {
        "redis_version": redis_version,
        "redis_major": redis_major,
        "server_mode": "standalone"
        if info.get("redis_mode") == "standalone"
        else "other",
        "instance_epoch_sha256": _epoch_sha256(run_id)
        if _RUN_ID.fullmatch(run_id) is not None
        else None,
        "bind_hosts": bind_hosts,
        "bind_configuration_valid": bind_valid,
        "protected_mode": True
        if protected_raw == "yes"
        else False
        if protected_raw == "no"
        else None,
        "max_memory_bytes": _safe_int(maxmemory_raw, 0, 8 * 1024**3),
        "maxmemory_policy": maxmemory_policy,
        "database_count": _safe_int(databases_raw, 1, 1024),
        "appendonly_enabled": True
        if appendonly_raw == "yes"
        else False
        if appendonly_raw == "no"
        else None,
        "snapshot_schedule_enabled": bool(save_raw.strip()),
    }
    return _build_preflight_receipt(
        endpoint=normalized_endpoint,
        policy=normalized_policy,
        required_redis_major=required_redis_major,
        required_redis_version=required_redis_version,
        observation=observation,
        measured_at=_format_utc(measured_time),
        expires_at=expires,
    )


def validate_redis_preflight_receipt(
    value: Any,
    *,
    endpoint: str,
    policy: Mapping[str, Any],
    required_redis_major: int = DEFAULT_REQUIRED_REDIS_MAJOR,
    required_redis_version: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate the closed, credential-free observation receipt."""

    if not isinstance(value, Mapping):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight receipt must be an object"
        )
    try:
        receipt = json.loads(canonical_json(value))
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight receipt is invalid"
        ) from None
    required_fields = {
        "schema_version",
        "measured_at",
        "expires_at",
        "endpoint",
        "policy_sha256",
        "requirements",
        "observation",
        "checks",
        "eligible",
        "claims",
        "receipt_sha256",
    }
    if set(receipt) != required_fields or receipt.get("schema_version") != PREFLIGHT_SCHEMA:
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight receipt is not closed"
        )
    measured = _parse_utc(receipt.get("measured_at"), "measured_at")
    expires = _parse_utc(receipt.get("expires_at"), "expires_at")
    if expires <= measured or expires - measured > _datetime.timedelta(
        seconds=MAX_PREFLIGHT_TTL_SECONDS
    ):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight receipt lifetime is invalid"
        )
    if not isinstance(receipt.get("observation"), Mapping):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight observation is invalid"
        )
    expected = _build_preflight_receipt(
        endpoint=_normalize_endpoint(endpoint),
        policy=policy,
        required_redis_major=required_redis_major,
        required_redis_version=required_redis_version,
        observation=receipt["observation"],
        measured_at=_format_utc(measured),
        expires_at=_format_utc(expires),
    )
    if canonical_json(receipt) != canonical_json(expected):
        raise RedisRuntimeError(
            "preflight_receipt_invalid", "Redis preflight receipt does not verify"
        )
    return receipt


def _reject_duplicate_members(pairs: Sequence[Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, item in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = item
    return result


def _reject_nonfinite(_value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _require_digest(value: Any) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise RedisRuntimeError("operation_invalid", "Redis operation digest is invalid")
    return value


def _bounded_int(value: Any, minimum: int, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > maximum
    ):
        raise RedisRuntimeError("operation_invalid", "Redis operation bound is invalid")
    return value


def _validate_request(raw: bytes, policy: Mapping[str, Any]) -> Dict[str, Any]:
    if (
        not isinstance(raw, bytes)
        or not raw
        or len(raw) > policy["transport"]["max_request_bytes"]
    ):
        raise RedisRuntimeError("operation_invalid", "Redis operation is unbounded")
    try:
        request = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, ValueError, TypeError):
        raise RedisRuntimeError("operation_invalid", "Redis operation is malformed") from None
    fields = {
        "schema_version",
        "action",
        "namespace",
        "policy_sha256",
        "instance_epoch_sha256",
        "payload",
        "atomicity",
        "automatic_retry",
        "request_sha256",
    }
    if (
        not isinstance(request, Mapping)
        or set(request) != fields
        or request.get("schema_version") != OPERATION_SCHEMA
        or request.get("action") not in _ALLOWED_ACTIONS
        or request.get("namespace") != policy["namespace"]
        or request.get("policy_sha256") != policy["policy_sha256"]
        or request.get("atomicity") != "single_server_operation_required"
        or request.get("automatic_retry") is not False
        or not isinstance(request.get("payload"), Mapping)
    ):
        raise RedisRuntimeError("operation_invalid", "Redis operation is not closed")
    basis = {key: item for key, item in request.items() if key != "request_sha256"}
    if request.get("request_sha256") != _digest_json(basis):
        raise RedisRuntimeError("operation_invalid", "Redis operation digest did not verify")
    _require_digest(request.get("instance_epoch_sha256"))
    _validate_action_payload(request, policy)
    return dict(request)


def _validate_cache_key(value: Any) -> str:
    if not isinstance(value, str) or _CACHE_KEY.fullmatch(value) is None:
        raise RedisRuntimeError("operation_invalid", "Redis cache key is invalid")
    return value


def _validate_lock_key(value: Any) -> str:
    if not isinstance(value, str) or _LOCK_KEY.fullmatch(value) is None:
        raise RedisRuntimeError("operation_invalid", "Redis lock key is invalid")
    return value


def _validate_action_payload(
    request: Mapping[str, Any], policy: Mapping[str, Any]
) -> None:
    action = request["action"]
    payload = request["payload"]
    if action == "get":
        if set(payload) != {"cache_key"}:
            raise RedisRuntimeError("operation_invalid", "Redis get payload is not closed")
        _validate_cache_key(payload["cache_key"])
        return
    if action == "put":
        fields = {
            "cache_key",
            "entry",
            "ttl_seconds",
            "priority_basis_points",
            "atomic_cardinality_limit",
            "deterministic_eviction_order",
            "cleanup_expired_before_admission",
            "stream_max_entries",
            "stream_max_age_seconds",
        }
        if set(payload) != fields:
            raise RedisRuntimeError("operation_invalid", "Redis put payload is not closed")
        key = _validate_cache_key(payload["cache_key"])
        try:
            entry = validate_redis_hot_cache_entry(payload["entry"], policy=policy)
        except RedisHotCacheError:
            raise RedisRuntimeError("operation_invalid", "Redis cache entry is invalid") from None
        if entry["cache_key"] != key:
            raise RedisRuntimeError("operation_invalid", "Redis cache entry binding is invalid")
        _bounded_int(payload["ttl_seconds"], 1, policy["values"]["max_ttl_seconds"])
        _bounded_int(payload["priority_basis_points"], 0, 10_000)
        if (
            payload["ttl_seconds"] != entry["ttl_seconds"]
            or payload["priority_basis_points"] != entry["priority_basis_points"]
            or payload["atomic_cardinality_limit"]
            != policy["values"]["max_key_count"]
            or payload["deterministic_eviction_order"] != policy["eviction"]["order"]
            or payload["cleanup_expired_before_admission"] is not True
            or payload["stream_max_entries"] != policy["streams"]["max_entries_each"]
            or payload["stream_max_age_seconds"] != policy["streams"]["max_age_seconds"]
        ):
            raise RedisRuntimeError("operation_invalid", "Redis put policy binding is invalid")
        return
    if action == "invalidate":
        fields = {
            "trigger",
            "replacement_sha256",
            "cache_keys",
            "scope",
            "stream_payload",
            "stream_max_entries",
            "stream_max_age_seconds",
        }
        if set(payload) != fields:
            raise RedisRuntimeError(
                "operation_invalid", "Redis invalidation payload is not closed"
            )
        keys = payload["cache_keys"]
        if (
            payload["trigger"] not in _INVALIDATION_TRIGGERS
            or not isinstance(keys, list)
            or len(keys) > MAX_INVALIDATION_KEYS
        ):
            raise RedisRuntimeError(
                "operation_invalid", "Redis invalidation payload is invalid"
            )
        normalized = [_validate_cache_key(key) for key in keys]
        _require_digest(payload["replacement_sha256"])
        if (
            normalized != sorted(set(normalized))
            or payload["scope"]
            != ("matching_generation" if not normalized else "exact_keys")
            or payload["stream_payload"]
            != "digests_reason_codes_and_timestamps_only"
            or payload["stream_max_entries"] != policy["streams"]["max_entries_each"]
            or payload["stream_max_age_seconds"] != policy["streams"]["max_age_seconds"]
        ):
            raise RedisRuntimeError(
                "operation_invalid", "Redis invalidation policy binding is invalid"
            )
        return
    if action == "acquire_lock":
        fields = {
            "lock_key",
            "holder_sha256",
            "ttl_seconds",
            "atomic_lock_limit",
            "wait_budget_ms",
            "attempt_count",
        }
        if set(payload) != fields:
            raise RedisRuntimeError("operation_invalid", "Redis lock payload is not closed")
        _validate_lock_key(payload["lock_key"])
        _require_digest(payload["holder_sha256"])
        _bounded_int(payload["ttl_seconds"], 1, policy["stampede"]["lock_ttl_seconds"])
        if (
            payload["atomic_lock_limit"] != policy["stampede"]["max_lock_count"]
            or payload["wait_budget_ms"] != 0
            or payload["attempt_count"] != 1
        ):
            raise RedisRuntimeError("operation_invalid", "Redis lock policy binding is invalid")
        return
    if action == "release_lock":
        fields = {"lock_key", "holder_sha256", "compare_and_delete", "attempt_count"}
        if set(payload) != fields:
            raise RedisRuntimeError("operation_invalid", "Redis unlock payload is not closed")
        _validate_lock_key(payload["lock_key"])
        _require_digest(payload["holder_sha256"])
        if payload["compare_and_delete"] is not True or payload["attempt_count"] != 1:
            raise RedisRuntimeError("operation_invalid", "Redis unlock policy binding is invalid")
        return
    raise RedisRuntimeError("operation_invalid", "Redis action is invalid")


# KEYS are fixed metadata structures under the cache namespace.  Dynamic query
# and lock keys are validated above and the preflight requires standalone mode;
# this runtime intentionally does not claim Redis Cluster support.
_ATOMIC_OPERATION_LUA = r'''
local registry = KEYS[1]
local members = KEYS[2]
local expiries = KEYS[3]
local tombstones = KEYS[4]
local lock_expiries = KEYS[5]
local invalidation_stream = KEYS[6]
local eviction_stream = KEYS[7]
local request = cjson.decode(ARGV[1])
local action = request['action']
local payload = request['payload']
local now_parts = redis.call('TIME')
local now_ms = tonumber(now_parts[1]) * 1000 + math.floor(tonumber(now_parts[2]) / 1000)

local function current_run_id()
  local info = redis.call('INFO', 'server')
  return string.match(info, 'run_id:([0-9a-f]+)')
end

local function cleanup_entries()
  local expired = redis.call('ZRANGEBYSCORE', expiries, '-inf', now_ms)
  for _, key in ipairs(expired) do
    local member = redis.call('HGET', members, key)
    if member then redis.call('ZREM', registry, member) end
    redis.call('HDEL', members, key)
    redis.call('ZREM', expiries, key)
  end
end

local function cleanup_locks()
  local expired = redis.call('ZRANGEBYSCORE', lock_expiries, '-inf', now_ms)
  for _, key in ipairs(expired) do
    redis.call('DEL', key)
    redis.call('ZREM', lock_expiries, key)
  end
end

local function trim_tombstones(max_entries, max_age_seconds)
  redis.call('ZREMRANGEBYSCORE', tombstones, '-inf', now_ms - max_age_seconds * 1000)
  local count = redis.call('ZCARD', tombstones)
  if count > max_entries then
    redis.call('ZREMRANGEBYRANK', tombstones, 0, count - max_entries - 1)
  end
  if redis.call('ZCARD', tombstones) > 0 then
    redis.call('EXPIRE', tombstones, max_age_seconds)
  end
end

local function stream_event(key, max_entries, max_age_seconds, fields)
  local args = {'XADD', key, 'MAXLEN', '=', max_entries, '*'}
  for _, value in ipairs(fields) do table.insert(args, value) end
  redis.call(unpack(args))
  redis.call('XTRIM', key, 'MINID', '=', tostring(now_ms - max_age_seconds * 1000) .. '-0')
  redis.call('EXPIRE', key, max_age_seconds)
end

cleanup_entries()
cleanup_locks()
trim_tombstones(tonumber(ARGV[3]), tonumber(ARGV[4]))

if action == 'get' then
  local key = payload['cache_key']
  local raw = redis.call('GET', key)
  if raw then
    local entry = cjson.decode(raw)
    return {'hit', redis.call('ZCARD', registry), current_run_id(), raw, entry['entry_sha256']}
  end
  if redis.call('ZSCORE', tombstones, key) then
    return {'evicted', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  return {'miss', redis.call('ZCARD', registry), current_run_id(), false, false}
end

if action == 'put' then
  local key = payload['cache_key']
  local entry = cjson.decode(ARGV[2])
  local old_member = redis.call('HGET', members, key)
  local evicted = false
  if not old_member and redis.call('ZCARD', registry) >= payload['atomic_cardinality_limit'] then
    local victim_rows = redis.call('ZRANGE', registry, 0, 0)
    if #victim_rows == 0 then
      return {'cardinality_rejected', redis.call('ZCARD', registry), current_run_id(), false, false}
    end
    local victim_member = victim_rows[1]
    local first = string.find(victim_member, '|', 1, true)
    local second = first and string.find(victim_member, '|', first + 1, true)
    if not second then
      return {'unavailable', redis.call('ZCARD', registry), current_run_id(), false, false}
    end
    local victim_key = string.sub(victim_member, second + 1)
    redis.call('DEL', victim_key)
    redis.call('ZREM', registry, victim_member)
    redis.call('HDEL', members, victim_key)
    redis.call('ZREM', expiries, victim_key)
    redis.call('ZADD', tombstones, now_ms, victim_key)
    stream_event(
      eviction_stream,
      payload['stream_max_entries'],
      payload['stream_max_age_seconds'],
      {'reason', 'deterministic_capacity_eviction', 'query_sha256', string.sub(victim_key, -64), 'at_ms', tostring(now_ms)}
    )
    evicted = true
  end
  local raw = ARGV[2]
  local stored = redis.pcall('SET', key, raw, 'EX', payload['ttl_seconds'])
  if type(stored) == 'table' and stored['err'] then
    if string.find(string.upper(stored['err']), 'OOM', 1, true) then
      return {'oom', redis.call('ZCARD', registry), current_run_id(), false, false}
    end
    return {'unavailable', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  if old_member then redis.call('ZREM', registry, old_member) end
  local member = string.format('%05d|%s|%s', payload['priority_basis_points'], entry['expires_at'], key)
  redis.call('HSET', members, key, member)
  redis.call('ZADD', registry, 0, member)
  redis.call('ZADD', expiries, now_ms + payload['ttl_seconds'] * 1000, key)
  redis.call('EXPIRE', registry, tonumber(ARGV[5]))
  redis.call('EXPIRE', members, tonumber(ARGV[5]))
  redis.call('EXPIRE', expiries, tonumber(ARGV[5]))
  redis.call('ZREM', tombstones, key)
  trim_tombstones(payload['stream_max_entries'], payload['stream_max_age_seconds'])
  local state = evicted and 'evicted' or 'stored'
  return {state, redis.call('ZCARD', registry), current_run_id(), false, entry['entry_sha256']}
end

if action == 'invalidate' then
  local keys = payload['cache_keys']
  if #keys == 0 then keys = redis.call('HKEYS', members) end
  for _, key in ipairs(keys) do
    local member = redis.call('HGET', members, key)
    redis.call('DEL', key)
    if member then redis.call('ZREM', registry, member) end
    redis.call('HDEL', members, key)
    redis.call('ZREM', expiries, key)
    redis.call('ZADD', tombstones, now_ms, key)
  end
  trim_tombstones(payload['stream_max_entries'], payload['stream_max_age_seconds'])
  stream_event(
    invalidation_stream,
    payload['stream_max_entries'],
    payload['stream_max_age_seconds'],
    {'reason', payload['trigger'], 'replacement_sha256', payload['replacement_sha256'], 'at_ms', tostring(now_ms)}
  )
  return {'invalidated', redis.call('ZCARD', registry), current_run_id(), false, false}
end

if action == 'acquire_lock' then
  local key = payload['lock_key']
  if redis.call('EXISTS', key) == 1 then
    return {'lock_contended', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  if redis.call('ZCARD', lock_expiries) >= payload['atomic_lock_limit'] then
    return {'cardinality_rejected', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  local stored = redis.pcall('SET', key, payload['holder_sha256'], 'NX', 'EX', payload['ttl_seconds'])
  if type(stored) == 'table' and stored['err'] then
    if string.find(string.upper(stored['err']), 'OOM', 1, true) then
      return {'oom', redis.call('ZCARD', registry), current_run_id(), false, false}
    end
    return {'unavailable', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  if not stored then
    return {'lock_contended', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  redis.call('ZADD', lock_expiries, now_ms + payload['ttl_seconds'] * 1000, key)
  redis.call('EXPIRE', lock_expiries, tonumber(ARGV[6]))
  return {'lock_acquired', redis.call('ZCARD', registry), current_run_id(), false, false}
end

if action == 'release_lock' then
  local key = payload['lock_key']
  local holder = redis.call('GET', key)
  if holder and holder == payload['holder_sha256'] then
    redis.call('DEL', key)
    redis.call('ZREM', lock_expiries, key)
    return {'lock_released', redis.call('ZCARD', registry), current_run_id(), false, false}
  end
  return {'lock_not_owned', redis.call('ZCARD', registry), current_run_id(), false, false}
end

return {'unavailable', redis.call('ZCARD', registry), current_run_id(), false, false}
'''.strip()


class DedicatedRedisRuntime:
    """Preflight-gated RESP transport for one dedicated Redis instance."""

    def __init__(
        self,
        *,
        endpoint: str,
        policy: Optional[Mapping[str, Any]] = None,
        credential: Optional[str] = None,
        timeout_seconds: float = 1.0,
        required_redis_major: int = DEFAULT_REQUIRED_REDIS_MAJOR,
        required_redis_version: Optional[str] = None,
        preflight_ttl_seconds: int = DEFAULT_PREFLIGHT_TTL_SECONDS,
        connection_factory: ConnectionFactory = _open_resp_connection,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._endpoint = _normalize_endpoint(endpoint)
        self._policy = validate_dedicated_redis_policy(
            build_dedicated_redis_policy() if policy is None else policy
        )
        self._credential = _validate_credential(credential)
        self._timeout_seconds = _validate_timeout(timeout_seconds)
        if not callable(connection_factory) or not callable(clock):
            raise RedisRuntimeError(
                "runtime_invalid", "Redis runtime dependencies must be callable"
            )
        self._required_redis_major = required_redis_major
        self._required_redis_version = required_redis_version
        self._preflight_ttl_seconds = preflight_ttl_seconds
        self._connection_factory = connection_factory
        self._clock = clock
        self._preflight_receipt: Optional[Dict[str, Any]] = None
        self._last_outcome_code: Optional[str] = None

    def __repr__(self) -> str:
        return (
            "DedicatedRedisRuntime(endpoint=%r, policy_sha256=%r, credential=<redacted>)"
            % (self._endpoint, self._policy["policy_sha256"])
        )

    @property
    def preflight_receipt(self) -> Optional[Dict[str, Any]]:
        if self._preflight_receipt is None:
            return None
        return json.loads(canonical_json(self._preflight_receipt))

    @property
    def last_outcome_code(self) -> Optional[str]:
        return self._last_outcome_code

    def preflight(self, *, measured_at: Optional[str] = None) -> Dict[str, Any]:
        receipt = observe_dedicated_redis(
            self._endpoint,
            policy=self._policy,
            credential=self._credential,
            timeout_seconds=self._timeout_seconds,
            required_redis_major=self._required_redis_major,
            required_redis_version=self._required_redis_version,
            measured_at=self._clock() if measured_at is None else measured_at,
            preflight_ttl_seconds=self._preflight_ttl_seconds,
            connection_factory=self._connection_factory,
        )
        self._preflight_receipt = validate_redis_preflight_receipt(
            receipt,
            endpoint=self._endpoint,
            policy=self._policy,
            required_redis_major=self._required_redis_major,
            required_redis_version=self._required_redis_version,
        )
        return json.loads(canonical_json(self._preflight_receipt))

    def adapter(self) -> RedisHotCacheAdapter:
        receipt = self._active_receipt()
        if receipt["eligible"] is not True:
            raise RedisRuntimeError(
                "preflight_rejected", "Redis instance does not match the dedicated policy"
            )
        return RedisHotCacheAdapter(
            endpoint=self._endpoint,
            transport=self,
            instance_epoch_sha256=receipt["observation"]["instance_epoch_sha256"],
            credential=self._credential,
            policy=self._policy,
            timeout_seconds=self._timeout_seconds,
        )

    def _active_receipt(self) -> Dict[str, Any]:
        if self._preflight_receipt is None:
            raise RedisRuntimeError(
                "preflight_required", "Redis preflight must pass before runtime use"
            )
        receipt = validate_redis_preflight_receipt(
            self._preflight_receipt,
            endpoint=self._endpoint,
            policy=self._policy,
            required_redis_major=self._required_redis_major,
            required_redis_version=self._required_redis_version,
        )
        if _parse_utc(self._clock(), "measured_at") >= _parse_utc(
            receipt["expires_at"], "expires_at"
        ):
            raise RedisRuntimeError(
                "preflight_expired", "Redis preflight expired before runtime use"
            )
        return receipt

    def __call__(
        self,
        endpoint: str,
        raw_request: bytes,
        timeout_seconds: float,
        credential: Optional[str],
    ) -> bytes:
        """Execute one validated adapter operation as one atomic EVAL command."""

        self._last_outcome_code = None
        if _normalize_endpoint(endpoint) != self._endpoint:
            raise RedisRuntimeError("endpoint_mismatch", "Redis endpoint changed")
        timeout = _validate_timeout(timeout_seconds)
        supplied = _validate_credential(credential)
        if (self._credential is None) != (supplied is None) or (
            self._credential is not None
            and supplied is not None
            and not hmac.compare_digest(self._credential, supplied)
        ):
            raise RedisRuntimeError(
                "credential_mismatch", "Redis runtime credential changed"
            )
        receipt = self._active_receipt()
        if receipt["eligible"] is not True:
            raise RedisRuntimeError(
                "preflight_rejected", "Redis instance does not match the dedicated policy"
            )
        request = _validate_request(raw_request, self._policy)
        if (
            request["instance_epoch_sha256"]
            != receipt["observation"]["instance_epoch_sha256"]
        ):
            raise RedisRuntimeError(
                "operation_epoch_mismatch", "Redis operation epoch changed"
            )
        namespace = self._policy["namespace"] + ":runtime:"
        keys = [
            namespace + "registry-order",
            namespace + "registry-members",
            namespace + "registry-expiries",
            namespace + "eviction-tombstones",
            namespace + "lock-expiries",
            namespace + "invalidation-stream",
            namespace + "eviction-stream",
        ]
        lua_payload = dict(request["payload"])
        entry_json = ""
        if request["action"] == "put":
            entry_json = canonical_json(lua_payload.pop("entry"))
        lua_request = {
            "action": request["action"],
            "payload": lua_payload,
        }
        try:
            connection = self._connection_factory(self._endpoint, timeout, self._credential)
            with connection:
                raw = connection.command(
                    "EVAL",
                    _ATOMIC_OPERATION_LUA,
                    len(keys),
                    *keys,
                    canonical_json(lua_request),
                    entry_json,
                    self._policy["streams"]["max_entries_each"],
                    self._policy["streams"]["max_age_seconds"],
                    self._policy["values"]["max_ttl_seconds"],
                    self._policy["stampede"]["lock_ttl_seconds"],
                )
        except RedisRespServerError as error:
            if error.code != "redis_oom":
                raise
            # A command-level OOM can occur before Lua executes.  The adapter
            # treats this synthetic state as unavailable and immediately uses
            # SQLite; the zero count is not used as cache truth.
            self._last_outcome_code = "redis_oom"
            return self._response(
                request=request,
                state="oom",
                key_count=0,
                instance_epoch_sha256=receipt["observation"][
                    "instance_epoch_sha256"
                ],
                entry=None,
                entry_sha256=None,
            )
        except RedisRuntimeError:
            raise
        except Exception:
            raise RedisRuntimeError(
                "transport_unavailable", "Redis loopback transport is unavailable"
            ) from None
        state, count, epoch, entry, entry_sha256 = self._decode_operation_response(raw)
        self._last_outcome_code = "redis_oom" if state == "oom" else state
        return self._response(
            request=request,
            state=state,
            key_count=count,
            instance_epoch_sha256=epoch,
            entry=entry,
            entry_sha256=entry_sha256,
        )

    def _decode_operation_response(
        self, value: Any
    ) -> Tuple[str, int, str, Optional[Mapping[str, Any]], Optional[str]]:
        if not isinstance(value, list) or len(value) != 5:
            raise RedisRuntimeError(
                "operation_response_invalid", "Redis operation response is invalid"
            )
        state = _decode_ascii(value[0], "operation state", maximum=64)
        allowed = {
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
        count = value[1]
        run_id = _decode_ascii(value[2], "run id", maximum=64)
        if (
            state not in allowed
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count < 0
            or count > self._policy["values"]["max_key_count"]
            or _RUN_ID.fullmatch(run_id) is None
        ):
            raise RedisRuntimeError(
                "operation_response_invalid", "Redis operation response is invalid"
            )
        entry: Optional[Mapping[str, Any]] = None
        if value[3] is not None:
            if not isinstance(value[3], bytes) or len(value[3]) > self._policy["values"][
                "max_value_bytes"
            ]:
                raise RedisRuntimeError(
                    "operation_response_invalid", "Redis entry response is invalid"
                )
            try:
                decoded = json.loads(
                    value[3].decode("utf-8", errors="strict"),
                    object_pairs_hook=_reject_duplicate_members,
                    parse_constant=_reject_nonfinite,
                )
            except (UnicodeDecodeError, ValueError, TypeError):
                raise RedisRuntimeError(
                    "operation_response_invalid", "Redis entry response is invalid"
                ) from None
            if not isinstance(decoded, Mapping):
                raise RedisRuntimeError(
                    "operation_response_invalid", "Redis entry response is invalid"
                )
            entry = dict(decoded)
        digest: Optional[str] = None
        if value[4] is not None:
            digest = _decode_ascii(value[4], "entry digest", maximum=64)
            _require_digest(digest)
        return state, count, _epoch_sha256(run_id), entry, digest

    @staticmethod
    def _response(
        *,
        request: Mapping[str, Any],
        state: str,
        key_count: int,
        instance_epoch_sha256: str,
        entry: Optional[Mapping[str, Any]],
        entry_sha256: Optional[str],
    ) -> bytes:
        return canonical_json(
            {
                "schema_version": TRANSPORT_RESPONSE_SCHEMA,
                "request_sha256": request["request_sha256"],
                "instance_epoch_sha256": instance_epoch_sha256,
                "state": state,
                "key_count": key_count,
                "entry": entry,
                "entry_sha256": entry_sha256,
            }
        ).encode("utf-8")


__all__ = [
    "DEFAULT_PREFLIGHT_TTL_SECONDS",
    "DEFAULT_REQUIRED_REDIS_MAJOR",
    "DedicatedRedisRuntime",
    "MAX_PREFLIGHT_TTL_SECONDS",
    "PREFLIGHT_SCHEMA",
    "RedisRespServerError",
    "RedisRuntimeError",
    "observe_dedicated_redis",
    "validate_redis_preflight_receipt",
]
