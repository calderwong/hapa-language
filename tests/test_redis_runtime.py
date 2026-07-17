import copy
import hashlib
import json
import unittest

from hapa_language.events import canonical_json
from hapa_language.hybrid_storage import build_hot_query_record
from hapa_language.redis_hot_cache import (
    build_dedicated_redis_policy,
    build_redis_hot_cache_entry,
)
from hapa_language.redis_runtime import (
    DedicatedRedisRuntime,
    RedisRespServerError,
    RedisRuntimeError,
    _encode_resp_command,
    validate_redis_preflight_receipt,
)


ENDPOINT = "redis://127.0.0.1:6388"
TOKEN = "runtime-private-token"
RUN_ID = "1" * 40
RESTARTED_RUN_ID = "2" * 40
NOW = "2026-07-17T05:30:00.000Z"


def digest(label):
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def cache_key(label="water"):
    return "hapa-language:v1:query:" + digest(label)


def bindings():
    return {
        "snapshot_sha256": digest("snapshot"),
        "ranking_sha256": digest("ranking"),
        "eligibility_sha256": digest("eligibility"),
        "card_retraction_sha256": digest("retractions"),
    }


class FakeConnection:
    def __init__(self, owner):
        self.owner = owner

    def __enter__(self):
        return self

    def __exit__(self, _kind, _value, _traceback):
        return None

    def command(self, *arguments):
        self.owner.commands.append(arguments)
        if arguments == ("INFO", "server"):
            return self.owner.info_response()
        if len(arguments) == 3 and arguments[:2] == ("CONFIG", "GET"):
            name = arguments[2]
            return [name.encode("ascii"), self.owner.config[name].encode("ascii")]
        if arguments and arguments[0] == "EVAL":
            if not self.owner.eval_results:
                raise AssertionError("unexpected EVAL")
            result = self.owner.eval_results.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result
        raise AssertionError("unexpected command: %r" % (arguments,))


class FakeConnectionFactory:
    def __init__(self, policy=None):
        selected = build_dedicated_redis_policy() if policy is None else policy
        self.version = "8.8.0"
        self.mode = "standalone"
        self.run_id = RUN_ID
        self.config = {
            "bind": "127.0.0.1 ::1",
            "protected-mode": "yes",
            "maxmemory": str(selected["deployment"]["max_memory_bytes"]),
            "maxmemory-policy": "noeviction",
            "databases": "1",
            "appendonly": "no",
            "save": "",
        }
        self.commands = []
        self.connects = []
        self.eval_results = []

    def info_response(self):
        return (
            "# Server\r\nredis_version:%s\r\nredis_mode:%s\r\nrun_id:%s\r\n"
            % (self.version, self.mode, self.run_id)
        ).encode("ascii")

    def __call__(self, endpoint, timeout, credential):
        self.connects.append((endpoint, timeout, credential))
        return FakeConnection(self)


def eval_result(state, *, count=0, run_id=RUN_ID, entry=None, entry_sha256=None):
    raw_entry = None if entry is None else canonical_json(entry).encode("utf-8")
    raw_digest = None if entry_sha256 is None else entry_sha256.encode("ascii")
    return [state.encode("ascii"), count, run_id.encode("ascii"), raw_entry, raw_digest]


class RedisRuntimeTests(unittest.TestCase):
    def runtime(self, factory, **overrides):
        options = {
            "endpoint": ENDPOINT,
            "credential": TOKEN,
            "connection_factory": factory,
            "clock": lambda: NOW,
            "required_redis_version": "8.8.0",
        }
        options.update(overrides)
        return DedicatedRedisRuntime(**options)

    def test_preflight_is_read_only_closed_exact_and_credential_free(self):
        factory = FakeConnectionFactory()
        runtime = self.runtime(factory)
        receipt = runtime.preflight(measured_at=NOW)

        self.assertTrue(receipt["eligible"])
        self.assertTrue(all(receipt["checks"].values()))
        self.assertEqual(receipt["observation"]["redis_version"], "8.8.0")
        self.assertEqual(receipt["observation"]["redis_major"], 8)
        self.assertEqual(receipt["observation"]["max_memory_bytes"], 512 * 1024 * 1024)
        self.assertEqual(receipt["observation"]["maxmemory_policy"], "noeviction")
        self.assertFalse(receipt["observation"]["appendonly_enabled"])
        self.assertFalse(receipt["observation"]["snapshot_schedule_enabled"])
        self.assertEqual(len(receipt["observation"]["instance_epoch_sha256"]), 64)
        rendered = canonical_json(receipt)
        self.assertNotIn(TOKEN, rendered)
        self.assertFalse(receipt["claims"]["credential_material_included"])
        self.assertFalse(receipt["claims"]["configuration_changed"])
        self.assertFalse(receipt["claims"]["cache_authoritative"])
        self.assertEqual(receipt["claims"]["canonical_store"], "hapa_language_sqlite")
        self.assertTrue(
            all(command[:2] in {("INFO", "server"), ("CONFIG", "GET")} for command in factory.commands)
        )
        self.assertEqual(
            validate_redis_preflight_receipt(
                receipt,
                endpoint=ENDPOINT,
                policy=build_dedicated_redis_policy(),
                required_redis_version="8.8.0",
            ),
            receipt,
        )

        tampered = copy.deepcopy(receipt)
        tampered["claims"]["cache_authoritative"] = True
        with self.assertRaises(RedisRuntimeError) as caught:
            validate_redis_preflight_receipt(
                tampered,
                endpoint=ENDPOINT,
                policy=build_dedicated_redis_policy(),
                required_redis_version="8.8.0",
            )
        self.assertEqual(caught.exception.code, "preflight_receipt_invalid")

        malformed = copy.deepcopy(receipt)
        malformed["observation"].pop("bind_hosts")
        with self.assertRaises(RedisRuntimeError) as caught:
            validate_redis_preflight_receipt(
                malformed,
                endpoint=ENDPOINT,
                policy=build_dedicated_redis_policy(),
                required_redis_version="8.8.0",
            )
        self.assertEqual(caught.exception.code, "preflight_receipt_invalid")

    def test_each_dedicated_instance_requirement_fails_closed(self):
        cases = {
            "redis_major_exact": ("version", "7.4.2"),
            "redis_version_exact_when_pinned": ("version", "8.8.1"),
            "standalone_server": ("mode", "cluster"),
            "instance_epoch_available": ("run_id", "not-a-run-id"),
            "bind_configuration_loopback_only": ("bind", "127.0.0.1 0.0.0.0"),
            "endpoint_host_is_bound": ("bind", "::1"),
            "protected_mode_enabled": ("protected-mode", "no"),
            "maxmemory_exact": ("maxmemory", "1234567"),
            "maxmemory_policy_exact": ("maxmemory-policy", "allkeys-lru"),
            "single_database_exact": ("databases", "16"),
            "appendonly_disabled": ("appendonly", "yes"),
            "snapshot_schedule_disabled": ("save", "3600 1"),
        }
        for expected_check, (field, value) in cases.items():
            with self.subTest(check=expected_check):
                factory = FakeConnectionFactory()
                if field == "version":
                    factory.version = value
                elif field == "mode":
                    factory.mode = value
                elif field == "run_id":
                    factory.run_id = value
                else:
                    factory.config[field] = value
                runtime = self.runtime(factory)
                receipt = runtime.preflight(measured_at=NOW)
                self.assertFalse(receipt["eligible"])
                self.assertFalse(receipt["checks"][expected_check])
                with self.assertRaises(RedisRuntimeError) as caught:
                    runtime.adapter()
                self.assertEqual(caught.exception.code, "preflight_rejected")

    def test_literal_loopback_only_and_credentials_never_enter_operation_bytes(self):
        for endpoint in (
            "redis://localhost:6388",
            "redis://127.0.0.2:6388",
            "redis://user:secret@127.0.0.1:6388",
            "rediss://127.0.0.1:6388",
            "redis://127.0.0.1:6388/1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(RedisRuntimeError) as caught:
                    DedicatedRedisRuntime(endpoint=endpoint)
                self.assertEqual(caught.exception.code, "endpoint_invalid")

        factory = FakeConnectionFactory()
        runtime = self.runtime(factory)
        runtime.preflight(measured_at=NOW)
        factory.eval_results.append(eval_result("miss"))
        result = runtime.adapter().lookup(cache_key(), measured_at=NOW, **bindings())
        self.assertEqual(result["state"], "miss")
        eval_command = [item for item in factory.commands if item[0] == "EVAL"][0]
        rendered = b"\n".join(
            item if isinstance(item, bytes) else str(item).encode("utf-8")
            for item in eval_command
        )
        self.assertNotIn(TOKEN.encode("utf-8"), rendered)
        self.assertIn(b"hapa-language:v1:runtime:registry-order", rendered)
        self.assertEqual(eval_command[2], 7)
        self.assertNotIn(TOKEN, repr(runtime))

    def test_unavailable_stale_evicted_oom_and_restart_are_typed_fallbacks(self):
        factory = FakeConnectionFactory()
        runtime = self.runtime(factory)
        runtime.preflight(measured_at=NOW)
        client = runtime.adapter()

        factory.eval_results.append(eval_result("evicted"))
        evicted = client.lookup(cache_key("evicted"), measured_at=NOW, **bindings())
        self.assertEqual(evicted["state"], "evicted")

        factory.eval_results.append(
            eval_result("hit", entry={"forged": True}, entry_sha256="a" * 64)
        )
        stale = client.lookup(cache_key("stale"), measured_at=NOW, **bindings())
        self.assertEqual(stale["state"], "stale")
        self.assertEqual(stale["reason"], "entry_invalid")

        factory.eval_results.append(
            RedisRespServerError("redis_oom", "safe bounded OOM")
        )
        oom = client.lookup(cache_key("oom"), measured_at=NOW, **bindings())
        self.assertEqual(oom["state"], "unavailable")
        self.assertEqual(oom["reason"], "redis_oom")
        self.assertEqual(runtime.last_outcome_code, "redis_oom")

        factory.eval_results.append(eval_result("miss", run_id=RESTARTED_RUN_ID))
        restarted = client.lookup(cache_key("restart"), measured_at=NOW, **bindings())
        self.assertEqual(restarted["state"], "restart_detected")

        factory.eval_results.append(RuntimeError("transport leaked " + TOKEN))
        unavailable = client.lookup(cache_key("down"), measured_at=NOW, **bindings())
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertEqual(unavailable["reason"], "transport_exception")
        self.assertNotIn(TOKEN, canonical_json(unavailable))

    def test_put_passes_exact_entry_json_without_lua_array_reencoding(self):
        factory = FakeConnectionFactory()
        runtime = self.runtime(factory)
        receipt = runtime.preflight(measured_at=NOW)
        policy = build_dedicated_redis_policy()
        query_basis = {
            "schema": "hapa.language.wikidict-query-result.v1",
            "snapshot_id": "fixture:empty",
            "snapshot_kind": "current_staged",
            "query": {
                "kind": "prefix_title",
                "language": "en",
                "target_language": "it",
                "prefix_utf8_hex": "78",
                "limit": 25,
            },
            "items": [],
            "next_cursor": None,
            "count": 0,
            "bounded": True,
            "network_required": False,
            "truth_boundary": "external_topic_identity_not_lexical_sense",
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
        }
        query_result = {
            **query_basis,
            "result_sha256": hashlib.sha256(
                canonical_json(query_basis).encode("utf-8")
            ).hexdigest(),
        }
        hot = build_hot_query_record(
            query_result, ttl_seconds=300, measured_at=NOW
        )
        entry = build_redis_hot_cache_entry(
            hot,
            policy=policy,
            instance_epoch_sha256=receipt["observation"]["instance_epoch_sha256"],
            **bindings(),
        )
        factory.eval_results.append(
            eval_result("stored", count=1, entry_sha256=entry["entry_sha256"])
        )
        result = runtime.adapter().store_entry(entry)
        self.assertEqual(result["state"], "stored")
        eval_command = [item for item in factory.commands if item[0] == "EVAL"][0]
        self.assertEqual(eval_command[11], canonical_json(entry))
        self.assertIn('"identity_ids":[]', eval_command[11])
        self.assertNotIn('"identity_ids"', eval_command[10])
        self.assertEqual(eval_command[12:], (4096, 86400, 3600, 5))

    def test_preflight_is_mandatory_short_lived_and_never_auto_refreshed(self):
        clock = [NOW]
        factory = FakeConnectionFactory()
        runtime = self.runtime(factory, clock=lambda: clock[0])
        with self.assertRaises(RedisRuntimeError) as caught:
            runtime.adapter()
        self.assertEqual(caught.exception.code, "preflight_required")

        runtime.preflight(measured_at=NOW)
        client = runtime.adapter()
        clock[0] = "2026-07-17T05:31:00.000Z"
        factory.eval_results.append(eval_result("miss"))
        result = client.lookup(cache_key(), measured_at=NOW, **bindings())
        self.assertEqual(result["state"], "unavailable")
        self.assertEqual(result["reason"], "transport_exception")
        self.assertFalse(any(command[0] == "EVAL" for command in factory.commands))
        with self.assertRaises(RedisRuntimeError) as caught:
            runtime.adapter()
        self.assertEqual(caught.exception.code, "preflight_expired")

    def test_malformed_operation_is_rejected_before_redis(self):
        factory = FakeConnectionFactory()
        runtime = self.runtime(factory)
        runtime.preflight(measured_at=NOW)
        with self.assertRaises(RedisRuntimeError) as caught:
            runtime(ENDPOINT, b"{}", 1.0, TOKEN)
        self.assertEqual(caught.exception.code, "operation_invalid")
        self.assertFalse(any(command[0] == "EVAL" for command in factory.commands))

    def test_resp_encoder_is_binary_safe_and_bounded(self):
        encoded = _encode_resp_command(["SET", "safe", "line\r\nvalue"])
        self.assertEqual(
            encoded,
            b"*3\r\n$3\r\nSET\r\n$4\r\nsafe\r\n$11\r\nline\r\nvalue\r\n",
        )
        with self.assertRaises(RedisRuntimeError) as caught:
            _encode_resp_command(["SET", b"x" * (2 * 1024 * 1024 + 1)])
        self.assertEqual(caught.exception.code, "resp_request_invalid")


if __name__ == "__main__":
    unittest.main()
