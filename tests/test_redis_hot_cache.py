import copy
import hashlib
import json
import traceback
import unittest

from hapa_language.events import canonical_json
from hapa_language.hybrid_storage import build_hot_query_record
from hapa_language.redis_hot_cache import (
    MAX_INVALIDATION_KEYS,
    POLICY_SCHEMA,
    TRANSPORT_RESPONSE_SCHEMA,
    RedisHotCacheAdapter,
    RedisHotCacheError,
    build_dedicated_redis_policy,
    build_redis_hot_cache_entry,
    validate_dedicated_redis_policy,
)


EPOCH = hashlib.sha256(b"redis-boot-one").hexdigest()
RESTARTED_EPOCH = hashlib.sha256(b"redis-boot-two").hexdigest()
SNAPSHOT = hashlib.sha256(b"snapshot").hexdigest()
RANKING = hashlib.sha256(b"ranking").hexdigest()
ELIGIBILITY = hashlib.sha256(b"eligibility").hexdigest()
RETRACTIONS = hashlib.sha256(b"card-retractions").hexdigest()
TOKEN = "redis-private-token"
ENDPOINT = "redis://127.0.0.1:6380"


def digest(value):
    return hashlib.sha256(value).hexdigest()


def opaque_id(label):
    return "urn:hapa:language:corpus:title:sha256:" + digest(label.encode("utf-8"))


def query_result(label="water", *, identity=None):
    item_identity = opaque_id(label) if identity is None else identity
    basis = {
        "schema": "hapa.language.wikidict-query-result.v1",
        "snapshot_id": "fixture:snapshot:20260716",
        "snapshot_kind": "current_staged",
        "query": {
            "kind": "prefix_title",
            "language": "en",
            "target_language": "it",
            "prefix_utf8_hex": label.encode("utf-8").hex(),
            "limit": 25,
        },
        "items": [
            {
                "identity": item_identity,
                "original_string": label,
                "learner_private_note": "learner-secret-" + label,
            }
        ],
        "next_cursor": None,
        "count": 1,
        "bounded": True,
        "network_required": False,
        "truth_boundary": "external_topic_identity_not_lexical_sense",
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }
    return {
        **basis,
        "result_sha256": hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest(),
    }


def hot_record(label="water", *, ttl=300, identity=None):
    return build_hot_query_record(
        query_result(label, identity=identity),
        ttl_seconds=ttl,
        measured_at="2026-07-16T20:00:00.000Z",
    )


def bindings():
    return {
        "snapshot_sha256": SNAPSHOT,
        "ranking_sha256": RANKING,
        "eligibility_sha256": ELIGIBILITY,
        "card_retraction_sha256": RETRACTIONS,
    }


def transport_response(request, epoch, state, key_count, *, entry=None, entry_sha256=None):
    return canonical_json(
        {
            "schema_version": TRANSPORT_RESPONSE_SCHEMA,
            "request_sha256": request["request_sha256"],
            "instance_epoch_sha256": epoch,
            "state": state,
            "key_count": key_count,
            "entry": entry,
            "entry_sha256": entry_sha256,
        }
    ).encode("utf-8")


class MemoryTransport:
    """Atomic test transport implementing the adapter's closed operation contract."""

    def __init__(self, epoch=EPOCH):
        self.epoch = epoch
        self.calls = []
        self.entries = {}
        self.tombstones = set()
        self.locks = {}

    def __call__(self, endpoint, raw, timeout, credential):
        request = json.loads(raw)
        self.calls.append((endpoint, raw, timeout, credential))
        action = request["action"]
        payload = request["payload"]
        if action == "put":
            key = payload["cache_key"]
            state = "stored"
            limit = payload["atomic_cardinality_limit"]
            if key not in self.entries and len(self.entries) >= limit:
                victim = min(
                    self.entries,
                    key=lambda candidate: (
                        self.entries[candidate]["priority_basis_points"],
                        self.entries[candidate]["expires_at"],
                        candidate,
                    ),
                )
                del self.entries[victim]
                self.tombstones.add(victim)
                state = "evicted"
            self.entries[key] = copy.deepcopy(payload["entry"])
            self.tombstones.discard(key)
            return transport_response(
                request,
                self.epoch,
                state,
                len(self.entries),
                entry_sha256=payload["entry"]["entry_sha256"],
            )
        if action == "get":
            key = payload["cache_key"]
            if key in self.entries:
                entry = copy.deepcopy(self.entries[key])
                return transport_response(
                    request,
                    self.epoch,
                    "hit",
                    len(self.entries),
                    entry=entry,
                    entry_sha256=entry["entry_sha256"],
                )
            state = "evicted" if key in self.tombstones else "miss"
            return transport_response(request, self.epoch, state, len(self.entries))
        if action == "invalidate":
            keys = payload["cache_keys"] or list(self.entries)
            for key in keys:
                if key in self.entries:
                    del self.entries[key]
                    self.tombstones.add(key)
            return transport_response(
                request, self.epoch, "invalidated", len(self.entries)
            )
        if action == "acquire_lock":
            key = payload["lock_key"]
            holder = payload["holder_sha256"]
            if key in self.locks:
                state = "lock_contended"
            elif len(self.locks) >= payload["atomic_lock_limit"]:
                state = "cardinality_rejected"
            else:
                self.locks[key] = holder
                state = "lock_acquired"
            return transport_response(request, self.epoch, state, len(self.entries))
        if action == "release_lock":
            key = payload["lock_key"]
            holder = payload["holder_sha256"]
            if self.locks.get(key) == holder:
                del self.locks[key]
                state = "lock_released"
            else:
                state = "lock_not_owned"
            return transport_response(request, self.epoch, state, len(self.entries))
        raise AssertionError("unknown action")


def small_policy():
    return build_dedicated_redis_policy(
        max_memory_bytes=1024 * 1024,
        max_key_count=2,
        max_value_bytes=32 * 1024,
        max_lock_count=2,
    )


def adapter(transport, *, policy=None, epoch=EPOCH, credential=TOKEN):
    return RedisHotCacheAdapter(
        endpoint=ENDPOINT,
        transport=transport,
        instance_epoch_sha256=epoch,
        credential=credential,
        policy=small_policy() if policy is None else policy,
    )


class RedisHotCacheTests(unittest.TestCase):
    def make_entry(self, label="water", *, ttl=300, policy=None, identity=None, priority=5000):
        selected_policy = small_policy() if policy is None else policy
        return build_redis_hot_cache_entry(
            hot_record(label, ttl=ttl, identity=identity),
            policy=selected_policy,
            instance_epoch_sha256=EPOCH,
            priority_basis_points=priority,
            **bindings(),
        )

    def test_dedicated_policy_is_deterministic_closed_and_explicit(self):
        first = build_dedicated_redis_policy()
        second = build_dedicated_redis_policy()
        self.assertEqual(first, second)
        self.assertEqual(first["schema_version"], POLICY_SCHEMA)
        self.assertEqual(first["deployment"]["topology"], "dedicated_single_purpose_loopback_instance")
        self.assertEqual(first["deployment"]["redis_maxmemory_policy"], "noeviction")
        self.assertEqual(first["values"]["max_key_count"], 4096)
        self.assertEqual(first["values"]["max_value_bytes"], 64 * 1024)
        self.assertEqual(first["values"]["max_ttl_seconds"], 3600)
        self.assertEqual(first["streams"]["max_entries_each"], 4096)
        self.assertEqual(first["streams"]["max_age_seconds"], 86400)
        self.assertEqual(
            first["eviction"]["order"],
            [
                "priority_basis_points_ascending",
                "expires_at_ascending",
                "cache_key_utf8_ascending",
            ],
        )
        self.assertTrue(first["authority"]["authoritative_hydration_required"])
        self.assertFalse(first["privacy"]["raw_corpus_text"])
        self.assertEqual(validate_dedicated_redis_policy(first), first)
        tampered = copy.deepcopy(first)
        tampered["deployment"]["redis_maxmemory_policy"] = "allkeys-lru"
        with self.assertRaises(RedisHotCacheError):
            validate_dedicated_redis_policy(tampered)

    def test_literal_loopback_only_and_ipv6_is_normalized(self):
        invalid = [
            "redis://localhost:6380",
            "redis://127.0.0.2:6380",
            "rediss://127.0.0.1:6380",
            "redis://127.0.0.1",
            "redis://user:secret@127.0.0.1:6380",
            "redis://127.0.0.1:6380/1",
            "redis://127.0.0.1:6380?token=bad",
        ]
        for endpoint in invalid:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(RedisHotCacheError) as caught:
                    RedisHotCacheAdapter(
                        endpoint=endpoint,
                        transport=lambda *_args: self.fail("transport called"),
                        instance_epoch_sha256=EPOCH,
                    )
                self.assertEqual(caught.exception.code, "endpoint_invalid")
                self.assertNotIn(endpoint, str(caught.exception))
        seen = []

        def ipv6_transport(endpoint, raw, timeout, credential):
            seen.append(endpoint)
            request = json.loads(raw)
            return transport_response(request, EPOCH, "miss", 0)

        client = RedisHotCacheAdapter(
            endpoint="redis://[::1]:6380/",
            transport=ipv6_transport,
            instance_epoch_sha256=EPOCH,
        )
        client.lookup(self.make_entry()["cache_key"], measured_at="2026-07-16T20:00:01.000Z", **bindings())
        self.assertEqual(seen, ["redis://[::1]:6380"])

    def test_entry_and_wire_payload_strip_raw_corpus_learner_and_credentials(self):
        record = hot_record("water")
        entry = self.make_entry("water")
        rendered_entry = canonical_json(entry)
        self.assertNotIn("water", rendered_entry)
        self.assertNotIn("learner-secret", rendered_entry)
        self.assertNotIn(TOKEN, rendered_entry)
        self.assertEqual(entry["identity_ids"], [opaque_id("water")])
        transport = MemoryTransport()
        result = adapter(transport).store_entry(entry)
        self.assertEqual(result["state"], "stored")
        raw = transport.calls[0][1]
        self.assertNotIn(b"water", raw)
        self.assertNotIn(b"learner-secret", raw)
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertEqual(record["result"]["items"][0]["original_string"], "water")
        with self.assertRaises(RedisHotCacheError) as caught:
            self.make_entry(identity="row:water")
        self.assertEqual(caught.exception.code, "privacy_ineligible")

    def test_atomic_application_cardinality_and_deterministic_eviction(self):
        transport = MemoryTransport()
        client = adapter(transport)
        first = self.make_entry("one", priority=9000)
        second = self.make_entry("two", priority=1000)
        third = self.make_entry("three", priority=5000)
        self.assertEqual(client.store_entry(first)["state"], "stored")
        self.assertEqual(client.store_entry(second)["state"], "stored")
        result = client.store_entry(third)
        self.assertEqual(result["state"], "evicted")
        self.assertEqual(result["key_count"], 2)
        self.assertIn(first["cache_key"], transport.entries)
        self.assertIn(third["cache_key"], transport.entries)
        self.assertNotIn(second["cache_key"], transport.entries)
        self.assertEqual(len(transport.calls), 3)
        request = json.loads(transport.calls[-1][1])
        self.assertEqual(request["payload"]["atomic_cardinality_limit"], 2)
        self.assertTrue(request["payload"]["cleanup_expired_before_admission"])

        def lying_transport(endpoint, raw, timeout, credential):
            request = json.loads(raw)
            return transport_response(
                request,
                EPOCH,
                "stored",
                3,
                entry_sha256=third["entry_sha256"],
            )

        refused = adapter(lying_transport).store_entry(third)
        self.assertEqual(refused["state"], "unavailable")
        self.assertEqual(refused["reason"], "cardinality_contract_invalid")

    def test_ttl_hit_before_expiry_and_stale_at_exact_expiry(self):
        transport = MemoryTransport()
        client = adapter(transport)
        entry = self.make_entry(ttl=300)
        client.store_entry(entry)
        before = client.lookup(
            entry["cache_key"], measured_at="2026-07-16T20:04:59.999Z", **bindings()
        )
        self.assertEqual(before["state"], "hit")
        self.assertTrue(before["authoritative_hydration_required"])
        at_expiry = client.lookup(
            entry["cache_key"], measured_at="2026-07-16T20:05:00.000Z", **bindings()
        )
        self.assertEqual(at_expiry["state"], "stale")
        self.assertEqual(at_expiry["reason"], "ttl_expired")
        self.assertEqual(at_expiry["identity_hints"], [])

    def test_all_four_generation_changes_invalidate_hits(self):
        transport = MemoryTransport()
        client = adapter(transport)
        entry = self.make_entry()
        client.store_entry(entry)
        cases = {
            "snapshot_sha256": "snapshot_invalidated",
            "ranking_sha256": "ranking_invalidated",
            "eligibility_sha256": "eligibility_invalidated",
            "card_retraction_sha256": "card_retraction_invalidated",
        }
        for field, expected_reason in cases.items():
            with self.subTest(field=field):
                changed = bindings()
                changed[field] = digest((field + "-changed").encode())
                result = client.lookup(
                    entry["cache_key"],
                    measured_at="2026-07-16T20:00:01.000Z",
                    **changed,
                )
                self.assertEqual(result["state"], "stale")
                self.assertEqual(result["reason"], expected_reason)

        for trigger in ("snapshot", "ranking", "eligibility", "card_retraction"):
            with self.subTest(trigger=trigger):
                result = client.invalidate(trigger, digest(trigger.encode()))
                self.assertEqual(result["state"], "invalidated")
                request = json.loads(transport.calls[-1][1])
                self.assertEqual(request["payload"]["trigger"], trigger)
                self.assertEqual(request["payload"]["stream_max_entries"], 4096)

    def test_evicted_unavailable_and_restart_are_typed(self):
        transport = MemoryTransport()
        client = adapter(transport)
        entry = self.make_entry()
        transport.tombstones.add(entry["cache_key"])
        evicted = client.lookup(
            entry["cache_key"], measured_at="2026-07-16T20:00:01.000Z", **bindings()
        )
        self.assertEqual(evicted["state"], "evicted")

        restarted_transport = MemoryTransport(epoch=RESTARTED_EPOCH)
        restarted = adapter(restarted_transport).lookup(
            entry["cache_key"], measured_at="2026-07-16T20:00:01.000Z", **bindings()
        )
        self.assertEqual(restarted["state"], "restart_detected")
        self.assertEqual(restarted["reason"], "instance_epoch_changed")

        def unavailable_transport(endpoint, raw, timeout, credential):
            raise RuntimeError("failed with " + TOKEN)

        unavailable = adapter(unavailable_transport).lookup(
            entry["cache_key"], measured_at="2026-07-16T20:00:01.000Z", **bindings()
        )
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertEqual(unavailable["reason"], "transport_exception")
        self.assertNotIn(TOKEN, canonical_json(unavailable))

    def test_resolution_always_uses_sqlite_and_fallback_identity_is_exact(self):
        entry = self.make_entry()
        canonical_result = query_result("water")
        observed_hints = []

        def loader(hints):
            observed_hints.append(hints)
            return copy.deepcopy(canonical_result)

        unavailable = adapter(
            lambda endpoint, raw, timeout, credential: (_ for _ in ()).throw(
                RuntimeError(TOKEN)
            )
        ).resolve(
            entry["cache_key"],
            authoritative_loader=loader,
            measured_at="2026-07-16T20:00:01.000Z",
            **bindings(),
        )
        self.assertEqual(unavailable["cache_state"], "unavailable")
        self.assertEqual(unavailable["result"], canonical_result)
        self.assertEqual(unavailable["source"], "hapa_language_sqlite")
        self.assertTrue(unavailable["authoritative"])
        self.assertFalse(unavailable["cache_authoritative"])
        self.assertEqual(observed_hints, [()])

        transport = MemoryTransport()
        client = adapter(transport)
        client.store_entry(entry)
        hit = client.resolve(
            entry["cache_key"],
            authoritative_loader=loader,
            measured_at="2026-07-16T20:00:01.000Z",
            **bindings(),
        )
        self.assertEqual(hit["cache_state"], "hit")
        self.assertTrue(hit["identity_hints_used"])
        self.assertEqual(observed_hints[-1], (opaque_id("water"),))
        self.assertEqual(hit["result"], canonical_result)

    def test_authoritative_change_marks_hint_stale_without_serving_cache(self):
        transport = MemoryTransport()
        client = adapter(transport)
        entry = self.make_entry("water")
        client.store_entry(entry)
        changed = query_result("water")
        changed["items"][0]["original_string"] = "changed-authoritative-value"
        basis = {key: value for key, value in changed.items() if key != "result_sha256"}
        changed["result_sha256"] = hashlib.sha256(
            canonical_json(basis).encode("utf-8")
        ).hexdigest()
        resolution = client.resolve(
            entry["cache_key"],
            authoritative_loader=lambda hints: changed,
            measured_at="2026-07-16T20:00:01.000Z",
            **bindings(),
        )
        self.assertEqual(resolution["cache_state"], "stale")
        self.assertEqual(resolution["cache_reason"], "authoritative_result_changed")
        self.assertEqual(resolution["result"], changed)
        self.assertTrue(resolution["identity_hints_used"])
        self.assertFalse(resolution["identity_hints_validated"])

    def test_stampede_locks_are_hashed_bounded_one_shot_and_non_spinning(self):
        transport = MemoryTransport()
        client = adapter(transport)
        key = self.make_entry()["cache_key"]
        holder = "private-worker-identity"
        acquired = client.acquire_stampede_lock(key, holder)
        self.assertEqual(acquired["state"], "lock_acquired")
        contended = client.acquire_stampede_lock(key, "another-worker")
        self.assertEqual(contended["state"], "lock_contended")
        request = json.loads(transport.calls[0][1])
        self.assertNotIn(holder, canonical_json(request))
        self.assertEqual(request["payload"]["attempt_count"], 1)
        self.assertEqual(request["payload"]["wait_budget_ms"], 0)
        self.assertEqual(request["payload"]["ttl_seconds"], 5)
        calls = len(transport.calls)
        with self.assertRaises(RedisHotCacheError):
            client.acquire_stampede_lock(key, holder, ttl_seconds=6)
        self.assertEqual(len(transport.calls), calls)
        self.assertEqual(client.release_stampede_lock(key, "wrong")["state"], "lock_not_owned")
        self.assertEqual(client.release_stampede_lock(key, holder)["state"], "lock_released")

    def test_all_counts_and_wire_bytes_fail_closed_before_authority_changes(self):
        transport = MemoryTransport()
        client = adapter(transport)
        key = self.make_entry()["cache_key"]
        with self.assertRaises(RedisHotCacheError) as caught:
            client.invalidate(
                "snapshot",
                SNAPSHOT,
                cache_keys=[key] * (MAX_INVALIDATION_KEYS + 1),
            )
        self.assertEqual(caught.exception.code, "invalidation_unbounded")
        self.assertEqual(transport.calls, [])

        tiny = build_dedicated_redis_policy(
            max_memory_bytes=1024 * 1024,
            max_key_count=2,
            max_value_bytes=1024,
            max_lock_count=2,
        )
        with self.assertRaises(RedisHotCacheError) as caught:
            self.make_entry(policy=tiny)
        self.assertEqual(caught.exception.code, "entry_unbounded")

        def oversized_response(endpoint, raw, timeout, credential):
            return b"x" * (small_policy()["transport"]["max_response_bytes"] + 1)

        unavailable = adapter(oversized_response).lookup(
            key, measured_at="2026-07-16T20:00:01.000Z", **bindings()
        )
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertEqual(unavailable["reason"], "response_unbounded_or_invalid")

    def test_token_never_leaks_through_repr_results_errors_or_tracebacks(self):
        captured = []

        def failing_transport(endpoint, raw, timeout, credential):
            captured.append((endpoint, raw, timeout, credential))
            raise RuntimeError("transport included " + TOKEN)

        client = adapter(failing_transport)
        entry = self.make_entry()
        result = client.lookup(
            entry["cache_key"], measured_at="2026-07-16T20:00:01.000Z", **bindings()
        )
        self.assertEqual(result["state"], "unavailable")
        self.assertNotIn(TOKEN, repr(client))
        self.assertNotIn(TOKEN, canonical_json(result))
        self.assertNotIn(TOKEN.encode(), captured[0][1])
        bad_token = "bad\r\ncredential"
        with self.assertRaises(RedisHotCacheError) as caught:
            adapter(MemoryTransport(), credential=bad_token)
        self.assertNotIn(bad_token, str(caught.exception))
        rendered = "".join(
            traceback.format_exception(
                type(caught.exception), caught.exception, caught.exception.__traceback__
            )
        )
        self.assertNotIn(bad_token, rendered)


if __name__ == "__main__":
    unittest.main()
