import base64
import copy
import hashlib
import hmac
import json
import select
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import IdentitySidecar, canonical_json
from hapa_language.storage import Storage
from hapa_language.sync import (
    HypercoreUnavailable,
    HypercoreSidecar,
    PeerSyncError,
    build_card_bundle,
    build_catalog_metadata,
)
from hapa_language.sync_runtime import PeerSyncRuntime, SyncRuntimeError


ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class FixtureSigner:
    def __init__(self):
        self.key_id = "fixture:sync-runtime-key"
        self.secret = b"sync-runtime-fixture"

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return base64.b64encode(
            hmac.new(self.secret, message, hashlib.sha256).digest()
        ).decode("ascii")

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and hmac.compare_digest(
            self.sign(message), signature
        )


class FakeHypercoreAdapter:
    def __init__(self):
        self.feeds = {}
        self.calls = []
        self.doctor_error = None
        self.append_error = None
        self.bad_receipt = False
        self.partial_verify = False

    def doctor(self):
        if self.doctor_error is not None:
            raise self.doctor_error
        return {
            "ok": True,
            "protocol": "hapa.language.hypercore-sidecar.v1",
            "available": True,
            "status": "available",
            "reason": None,
            "node": {"version": "25.2.1", "supported": True},
            "dependencies": {
                "hypercore": {
                    "version": "11.33.2",
                    "expected": "11.33.2",
                    "available": True,
                },
                "hyperswarm": {
                    "version": "4.17.0",
                    "expected": "4.17.0",
                    "available": True,
                },
            },
            "features": {
                "actual_hypercore": True,
                "sparse_blocks": True,
                "catalog_and_bundle_cores": True,
                "loopback_serve": True,
                "autobase": False,
                "hyperbee": False,
            },
        }

    @staticmethod
    def _key(feed_id):
        return hashlib.sha256(feed_id.encode("utf-8")).hexdigest()

    def init_feed(self, feed_id, *, feed_type, metadata=None):
        self.calls.append(("init", feed_id, feed_type, copy.deepcopy(metadata)))
        existing = self.feeds.get(feed_id)
        if existing is None:
            existing = {
                "feed_id": feed_id,
                "feed_type": feed_type,
                "feed_key": self._key(feed_id),
                "events": [],
                "metadata": copy.deepcopy(metadata or {}),
            }
            self.feeds[feed_id] = existing
            idempotent = False
        else:
            if existing["feed_type"] != feed_type:
                raise PeerSyncError("feed_conflict: unsafe detail")
            idempotent = True
        return {
            "ok": True,
            "status": "ready",
            "idempotent": idempotent,
            "feed_id": feed_id,
            "feed_type": feed_type,
            "feed_key": existing["feed_key"],
            "feed_length": len(existing["events"]) + 1,
            "declaration": {
                "schema_version": "hapa.language.hypercore-feed.v1",
                "feed_id": feed_id,
                "feed_type": feed_type,
                "feed_key": existing["feed_key"],
                "privacy_class": "public_knowledge",
                "metadata": copy.deepcopy(existing["metadata"]),
            },
        }

    def append(self, feed_id, event):
        self.calls.append(("append", feed_id, event["event_id"]))
        if self.append_error is not None:
            raise self.append_error
        feed = self.feeds[feed_id]
        existing = next(
            (item for item in feed["events"] if item["event_id"] == event["event_id"]),
            None,
        )
        if existing is None:
            feed["events"].append(copy.deepcopy(event))
            index = len(feed["events"])
            idempotent = False
        else:
            index = feed["events"].index(existing) + 1
            idempotent = True
        digest = "f" * 64 if self.bad_receipt else event["digest"]
        return {
            "ok": True,
            "status": "acknowledged",
            "idempotent": idempotent,
            "receipt": {
                "feed_key": feed["feed_key"],
                "block_index": index,
                "feed_length": index + 1,
                "event_id": event["event_id"],
                "digest": digest,
            },
        }

    def inspect(self, *, feed_id=None, feed_key=None):
        feed = self._feed(feed_id, feed_key)
        blocks = [
            {
                "index": 0,
                "value": {
                    "protocol": "hapa.language.hypercore-sidecar.v1",
                    "feed_id": feed["feed_id"],
                    "feed_type": feed["feed_type"],
                    "feed_key": feed["feed_key"],
                },
            }
        ]
        blocks.extend(
            {"index": index, "value": copy.deepcopy(event)}
            for index, event in enumerate(feed["events"], start=1)
        )
        length = len(blocks)
        return {
            "ok": True,
            "status": "complete",
            "feed_id": feed["feed_id"],
            "feed_type": feed["feed_type"],
            "feed_key": feed["feed_key"],
            "role": "origin",
            "feed_length": length,
            "contiguous_length": length,
            "available_blocks": list(range(length)),
            "missing_blocks": [],
            "blocks": blocks,
        }

    def verify(self, *, feed_id=None, feed_key=None):
        feed = self._feed(feed_id, feed_key)
        length = len(feed["events"]) + 1
        return {
            "ok": True,
            "status": "partial" if self.partial_verify else "verified",
            "feed_id": feed["feed_id"],
            "feed_key": feed["feed_key"],
            "feed_length": length,
            "verified_blocks": (
                [0] if self.partial_verify else list(range(length))
            ),
            "missing_blocks": [1] if self.partial_verify and length > 1 else [],
            "unverified_blocks": [],
            "errors": [],
        }

    def sync_select(self, *, host, port, selections, max_blocks=None):
        self.calls.append(("select", host, port, copy.deepcopy(selections), max_blocks))
        values = []
        for selection in selections:
            blocks = selection.get("blocks", [])
            receipts = []
            for raw in blocks:
                if isinstance(raw, int):
                    index = raw
                    event_id = "event:%d" % index
                    digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
                else:
                    index = raw["index"]
                    event_id = raw.get("event_id", "event:%d" % index)
                    digest = raw.get(
                        "digest",
                        hashlib.sha256(event_id.encode("utf-8")).hexdigest(),
                    )
                receipts.append(
                    {
                        "feed_key": selection["feed_key"],
                        "block_index": index,
                        "feed_length": index + 2,
                        "event_id": event_id,
                        "digest": digest,
                    }
                )
            values.append(
                {
                    "feed_key": selection["feed_key"],
                    "feed_id": "replica:" + selection["feed_key"][:8],
                    "feed_type": "bundle",
                    "feed_length": max([1] + [item["block_index"] + 2 for item in receipts]),
                    "status": "complete",
                    "requested_blocks": [0] + [item["block_index"] for item in receipts],
                    "downloaded_blocks": [0] + [item["block_index"] for item in receipts],
                    "already_present_blocks": [],
                    "remaining_blocks": [],
                    "unverified_blocks": [],
                    "missing_ancestry": {},
                    "missing_media": [],
                    "receipts": receipts,
                }
            )
        return {
            "ok": True,
            "status": "complete",
            "sparse": True,
            "resumed": False,
            "selections": values,
            "local_feed_keys": sorted(item["feed_key"] for item in selections),
        }

    def _feed(self, feed_id, feed_key):
        if feed_id is not None:
            return self.feeds[feed_id]
        return next(item for item in self.feeds.values() if item["feed_key"] == feed_key)


class PeerSyncRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.storage = Storage(self.root)
        self.signer = FixtureSigner()
        self.adapter = FakeHypercoreAdapter()
        self.runtime = PeerSyncRuntime(
            self.root, storage=self.storage, adapter=self.adapter
        )

    def tearDown(self):
        self.temporary.cleanup()

    def bundle(self, code="c01"):
        return build_card_bundle(
            card=load("data/cards/%s.json" % code),
            graph=load("data/graph/%s.json" % code),
            claim_set=load("data/claims/%s.json" % code),
            source_registry=load("data/source-registry.json"),
            signer=self.signer,
            feed_id="bundle:%s:origin" % code,
            actor_id="curator:fixture",
            generated_at="2026-07-15T00:00:00.000Z",
        )

    def queue(self, event):
        accepted = self.storage.append_event(
            "public", event, verifier=self.signer
        )
        self.assertTrue(accepted.accepted, accepted.reason)
        return self.storage.queue_publication(
            event["event_id"],
            audience="selected-peers",
            license_id="CC-BY-4.0",
            identity_mode="attributed",
        )

    def test_default_adapter_construction_is_lazy(self):
        with tempfile.TemporaryDirectory() as state:
            runtime = PeerSyncRuntime(state)
            self.assertIsNotNone(runtime.adapter)
            self.assertFalse((Path(state) / "hypercore").exists())

    def test_doctor_and_failures_are_sanitized(self):
        secret = "/Users/example/secret/HAPA_PRIVATE_CANARY_NEVER_RETURN"
        self.adapter.doctor_error = HypercoreUnavailable(secret)
        status = self.runtime.status()
        encoded = canonical_json(status)
        self.assertEqual(status["status"], "unavailable")
        self.assertNotIn(secret, encoded)
        self.assertNotIn("HAPA_PRIVATE_CANARY", encoded)

        self.adapter.doctor_error = None
        event = self.bundle()
        self.runtime.init(
            {"feed_id": event["feed_id"], "feed_type": "bundle"}
        )
        self.adapter.append_error = PeerSyncError("invalid_event: " + secret)
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.append({"feed_id": event["feed_id"], "event": event})
        self.assertEqual(caught.exception.code, "invalid_event")
        self.assertNotIn(secret, canonical_json(caught.exception.as_dict()))

    def test_doctor_requires_every_essential_transfer_feature(self):
        original_doctor = self.adapter.doctor
        essential = (
            "actual_hypercore",
            "sparse_blocks",
            "catalog_and_bundle_cores",
            "loopback_serve",
        )
        for feature in essential:
            with self.subTest(feature=feature):
                def missing_feature(feature=feature):
                    response = original_doctor()
                    response["features"][feature] = False
                    return response

                self.adapter.doctor = missing_feature
                doctor = self.runtime.doctor()
                self.assertFalse(doctor["available"])
                self.assertEqual(doctor["status"], "degraded")
                self.assertFalse(doctor["features"][feature])
                with self.assertRaises(SyncRuntimeError) as caught:
                    self.runtime.init(
                        {"feed_id": "bundle:missing-feature", "feed_type": "bundle"}
                    )
                self.assertEqual(caught.exception.code, "peer_sync_degraded")
        self.adapter.doctor = original_doctor
        self.assertTrue(self.runtime.doctor()["available"])

    def test_init_append_inspect_and_verify_are_idempotent(self):
        event = self.bundle()
        command = {"feed_id": event["feed_id"], "feed_type": "bundle"}
        first_init = self.runtime.init(command)
        second_init = self.runtime.init(command)
        self.assertFalse(first_init["idempotent"])
        self.assertTrue(second_init["idempotent"])
        self.assertEqual(first_init["feed_key"], second_init["feed_key"])

        first = self.runtime.append(
            {"feed_id": event["feed_id"], "event": event}
        )
        second = self.runtime.append(
            {"feed_id": event["feed_id"], "event": event}
        )
        self.assertFalse(first["idempotent"])
        self.assertTrue(second["idempotent"])
        self.assertEqual(first["receipt"], second["receipt"])
        self.assertEqual(first["receipt"]["feed_length"], 2)
        inspected = self.runtime.inspect({"feed_id": event["feed_id"]})
        verified = self.runtime.verify({"feed_key": first["receipt"]["feed_key"]})
        self.assertEqual(inspected["feed_length"], 2)
        self.assertEqual(verified["status"], "verified")

        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.init(
                {
                    "feed_id": event["feed_id"],
                    "feed_type": "bundle",
                    "metadata": {"scope": "different"},
                }
            )
        self.assertEqual(caught.exception.code, "feed_metadata_mismatch")

    def test_mutation_plans_validate_without_adapter_or_state_changes(self):
        before = list(self.adapter.calls)
        initialized = self.runtime.plan(
            "init", {"feed_id": "bundle:plan", "feed_type": "bundle"}
        )
        selected = self.runtime.plan(
            "pull",
            {
                "host": "127.0.0.1",
                "port": 8899,
                "selections": [{"feed_key": "a" * 64, "blocks": [1]}],
            },
        )
        self.assertTrue(initialized["dry_run"])
        self.assertEqual(selected["plan"]["selection_count"], 1)
        self.assertEqual(before, self.adapter.calls)
        self.assertFalse((self.root / "hypercore").exists())

    def test_adapter_feed_identity_and_length_splices_are_rejected(self):
        original_init = self.adapter.init_feed

        def malformed_init(*args, **kwargs):
            response = original_init(*args, **kwargs)
            response["declaration"] = dict(response["declaration"])
            response["declaration"]["feed_key"] = "f" * 64
            return response

        self.adapter.init_feed = malformed_init
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.init({"feed_id": "bundle:splice", "feed_type": "bundle"})
        self.assertEqual(caught.exception.code, "invalid_sidecar_response")

        self.adapter.init_feed = original_init
        event = self.bundle()
        self.runtime.init({"feed_id": event["feed_id"], "feed_type": "bundle"})
        original_inspect = self.adapter.inspect

        def malformed_inspect(*args, **kwargs):
            response = original_inspect(*args, **kwargs)
            response["feed_length"] += 1
            return response

        self.adapter.inspect = malformed_inspect
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.inspect({"feed_id": event["feed_id"]})
        self.assertEqual(caught.exception.code, "invalid_sidecar_response")

    def test_private_data_is_denied_before_adapter_call(self):
        event = self.bundle()
        event["payload"]["raw_transcript"] = "never publish"
        before = list(self.adapter.calls)
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.append({"feed_id": event["feed_id"], "event": event})
        self.assertEqual(caught.exception.code, "private_data_denied")
        self.assertEqual(self.adapter.calls, before)

    def test_push_acknowledges_only_after_verified_sidecar_receipt(self):
        event = self.bundle()
        self.queue(event)
        pending = self.runtime.status(event_id=event["event_id"])
        self.assertEqual(pending["status"], "pending")
        self.assertFalse(pending["acknowledged"])

        pushed = self.runtime.push({"event_id": event["event_id"]})
        self.assertTrue(pushed["acknowledged"])
        self.assertEqual(pushed["receipt_source"], "verified_hypercore_append")
        self.assertTrue(
            self.storage.publication_state(event["event_id"])["acknowledged"]
        )
        retried = self.runtime.push({"event_id": event["event_id"]})
        self.assertTrue(retried["idempotent"])
        self.assertEqual(retried["receipt"], pushed["receipt"])
        self.assertEqual(retried["receipt_source"], "stored_immutable_receipt")

    def test_real_sidecar_shared_identity_push_appends_verifies_and_acks_once(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is not installed")
        with tempfile.TemporaryDirectory() as state:
            root = Path(state)
            storage = Storage(root)
            identity = IdentitySidecar(root, node_binary=node)
            adapter = HypercoreSidecar(root, node_binary=node)
            doctor = adapter.doctor()
            if doctor.get("status") != "available":
                self.skipTest("locked Hypercore dependencies are unavailable")
            event = build_card_bundle(
                card=load("data/cards/c01.json"),
                graph=load("data/graph/c01.json"),
                claim_set=load("data/claims/c01.json"),
                source_registry=load("data/source-registry.json"),
                signer=identity,
                feed_id="bundle:c01:real-runtime",
                actor_id="curator:real-runtime-fixture",
                generated_at="2026-07-15T00:02:00.000Z",
            )
            accepted = storage.append_event("public", event, verifier=identity)
            self.assertTrue(accepted.accepted, accepted.reason)
            storage.queue_publication(
                event["event_id"],
                audience="selected-peers",
                license_id="CC-BY-4.0",
                identity_mode="attributed",
            )
            runtime = PeerSyncRuntime(root, storage=storage, adapter=adapter)
            pushed = runtime.push({"event_id": event["event_id"]})
            self.assertTrue(pushed["acknowledged"])
            self.assertEqual(pushed["receipt"]["block_index"], 1)
            self.assertEqual(pushed["receipt"]["feed_length"], 2)
            inspection = runtime.inspect({"feed_id": event["feed_id"]})
            verification = runtime.verify({"feed_id": event["feed_id"]})
            self.assertEqual(inspection["blocks"][1]["value"], event)
            self.assertEqual(verification["status"], "verified")
            self.assertEqual(verification["verified_blocks"], [0, 1])
            retried = runtime.push({"event_id": event["event_id"]})
            self.assertTrue(retried["idempotent"])
            self.assertEqual(retried["receipt"], pushed["receipt"])
            connection = storage.connect("public")
            try:
                count = connection.execute(
                    "SELECT COUNT(*) AS total FROM publication_acknowledgements"
                ).fetchone()["total"]
            finally:
                connection.close()
            self.assertEqual(count, 1)
            self.assertEqual(
                runtime.inspect({"feed_id": event["feed_id"]})["feed_length"], 2
            )

    def test_real_sidecar_sparse_pull_passes_runtime_response_contract(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is not installed")
        with tempfile.TemporaryDirectory() as state:
            root = Path(state)
            origin = root / "origin"
            peer = root / "peer"
            origin.mkdir()
            peer.mkdir()
            identity = IdentitySidecar(origin, node_binary=node)
            origin_adapter = HypercoreSidecar(origin, node_binary=node)
            peer_adapter = HypercoreSidecar(peer, node_binary=node)
            if origin_adapter.doctor().get("status") != "available":
                self.skipTest("locked Hypercore dependencies are unavailable")
            event = build_card_bundle(
                card=load("data/cards/c01.json"),
                graph=load("data/graph/c01.json"),
                claim_set=load("data/claims/c01.json"),
                source_registry=load("data/source-registry.json"),
                signer=identity,
                feed_id="bundle:c01:real-pull",
                actor_id="curator:real-pull-fixture",
                generated_at="2026-07-15T00:03:00.000Z",
            )
            initialized = origin_adapter.init_feed(
                event["feed_id"], feed_type="bundle"
            )
            appended = origin_adapter.append(event["feed_id"], event)
            server = subprocess.Popen(
                [
                    node,
                    str(ROOT / "sidecar" / "hypercore.mjs"),
                    "--state-root",
                    str(origin),
                    "serve",
                    "--port",
                    "0",
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                ready, _, _ = select.select([server.stdout], [], [], 15)
                self.assertTrue(ready, "Hypercore server did not announce readiness")
                announcement = json.loads(server.stdout.readline())
                self.assertTrue(announcement["ok"], announcement)
                runtime = PeerSyncRuntime(peer, adapter=peer_adapter)
                result = runtime.pull(
                    {
                        "host": "127.0.0.1",
                        "port": announcement["port"],
                        "selections": [
                            {
                                "feed_key": initialized["feed_key"],
                                "blocks": [
                                    {
                                        "index": 1,
                                        "event_id": event["event_id"],
                                        "digest": event["digest"],
                                    }
                                ],
                            }
                        ],
                    }
                )
                self.assertEqual(result["status"], "complete")
                self.assertEqual(result["selections"][0]["requested_blocks"], [0, 1])
                self.assertEqual(result["transfer_receipts"], [appended["receipt"]])
                self.assertFalse(result["acknowledged"])
                self.assertEqual(result["publication_state"], "unchanged")
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)
                if server.stdout is not None:
                    server.stdout.close()
                if server.stderr is not None:
                    server.stderr.close()

    def test_bad_or_unverified_append_receipt_never_acknowledges(self):
        event = self.bundle()
        self.queue(event)
        self.adapter.bad_receipt = True
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.push({"event_id": event["event_id"]})
        self.assertEqual(caught.exception.code, "invalid_append_receipt")
        self.assertFalse(
            self.storage.publication_state(event["event_id"])["acknowledged"]
        )

        self.adapter.bad_receipt = False
        self.adapter.partial_verify = True
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.push({"event_id": event["event_id"]})
        self.assertEqual(caught.exception.code, "append_receipt_unverified")
        self.assertFalse(
            self.storage.publication_state(event["event_id"])["acknowledged"]
        )

    def test_pull_receipts_never_acknowledge_origin_intent_and_host_is_loopback(self):
        event = self.bundle()
        self.queue(event)
        feed_key = "a" * 64
        command = {
            "host": "127.0.0.1",
            "port": 8899,
            "selections": [
                {
                    "feed_key": feed_key,
                    "blocks": [
                        {
                            "index": 1,
                            "event_id": event["event_id"],
                            "digest": event["digest"],
                        }
                    ],
                }
            ],
        }
        result = self.runtime.pull(command)
        self.assertFalse(result["acknowledged"])
        self.assertEqual(result["publication_state"], "unchanged")
        self.assertEqual(len(result["transfer_receipts"]), 1)
        self.assertFalse(
            self.storage.publication_state(event["event_id"])["acknowledged"]
        )

        denied = copy.deepcopy(command)
        denied["host"] = "169.254.169.254"
        before = list(self.adapter.calls)
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.select(denied)
        self.assertEqual(caught.exception.code, "loopback_required")
        self.assertEqual(before, self.adapter.calls)

        unexpected = copy.deepcopy(command)
        unexpected["selections"][0]["authorization"] = "must-not-cross-boundary"
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.select(unexpected)
        self.assertEqual(caught.exception.code, "invalid_request")
        self.assertEqual(before, self.adapter.calls)

    def test_transfer_rejects_status_key_and_receipt_correspondence_splices(self):
        feed_key = "a" * 64
        command = {
            "host": "127.0.0.1",
            "port": 8899,
            "selections": [{"feed_key": feed_key, "blocks": [1]}],
        }
        original_select = self.adapter.sync_select

        def wrong_status(response):
            response["status"] = "partial"

        def invalid_local_key(response):
            response["local_feed_keys"] = ["not-a-feed-key"]

        def receipt_from_another_feed(response):
            response["selections"][0]["receipts"][0]["feed_key"] = "b" * 64

        def unknown_selection_shape(response):
            response["selections"][0]["private_extension"] = "not-forwarded"

        def malformed_ancestry(response):
            response["status"] = "partial"
            selection = response["selections"][0]
            selection["status"] = "partial"
            selection["unverified_blocks"] = [1]
            selection["missing_ancestry"] = {"1": [{}]}
            selection["receipts"] = []

        for name, mutate in (
            ("status", wrong_status),
            ("local-feed-key", invalid_local_key),
            ("receipt-feed", receipt_from_another_feed),
            ("selection-shape", unknown_selection_shape),
            ("ancestry-shape", malformed_ancestry),
        ):
            with self.subTest(splice=name):
                def tampered_select(mutate=mutate, **kwargs):
                    response = original_select(**kwargs)
                    mutate(response)
                    return response

                self.adapter.sync_select = tampered_select
                with self.assertRaises(SyncRuntimeError) as caught:
                    self.runtime.pull(command)
                self.assertEqual(caught.exception.code, "invalid_sidecar_response")
        self.adapter.sync_select = original_select

    def test_catalog_selection_is_deterministic_and_does_not_project_trust(self):
        first = self.bundle("c01")
        second = self.bundle("c02")
        entries = [
            {
                "bundle_id": first["payload"]["bundle_id"],
                "card_id": first["payload"]["card_id"],
                "card_version": first["payload"]["card_version"],
                "languages": first["payload"]["languages"],
                "communities": first["payload"]["communities"],
                "availability": first["payload"]["availability"],
                "media": [],
                "feed_key": "b" * 64,
                "block_index": 1,
                "feed_length": 3,
                "event_id": first["event_id"],
                "digest": first["digest"],
            },
            {
                "bundle_id": second["payload"]["bundle_id"],
                "card_id": second["payload"]["card_id"],
                "card_version": second["payload"]["card_version"],
                "languages": second["payload"]["languages"],
                "communities": second["payload"]["communities"],
                "availability": second["payload"]["availability"],
                "media": [],
                "feed_key": "a" * 64,
                "block_index": 2,
                "feed_length": 4,
                "event_id": second["event_id"],
                "digest": second["digest"],
            },
        ]
        catalog = build_catalog_metadata(
            list(reversed(entries)),
            signer=self.signer,
            feed_id="catalog:origin",
            actor_id="curator:fixture",
            generated_at="2026-07-15T00:01:00.000Z",
        )
        first_result = self.runtime.catalog({"catalog_event": catalog})
        second_result = self.runtime.catalog({"catalog_event": copy.deepcopy(catalog)})
        self.assertEqual(first_result, second_result)
        self.assertEqual(first_result["entry_count"], 2)
        self.assertEqual(
            [item["feed_key"] for item in first_result["selections"]],
            ["a" * 64, "b" * 64],
        )
        self.assertFalse(first_result["acknowledged"])
        self.assertEqual(
            first_result["truth_state"], "unverified_selection_preview"
        )

    def test_dispatch_uses_exact_action_request_contracts(self):
        self.assertEqual(
            self.runtime.dispatch("status")["action"], "sync.status"
        )
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.dispatch("doctor", {"unexpected": True})
        self.assertEqual(caught.exception.code, "invalid_request")
        with self.assertRaises(SyncRuntimeError) as caught:
            self.runtime.dispatch("not-real", {})
        self.assertEqual(caught.exception.code, "unsupported_sync_action")


if __name__ == "__main__":
    unittest.main()
