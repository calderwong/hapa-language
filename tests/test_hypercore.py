import copy
import hashlib
import json
import select
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import (
    IdentitySidecar,
    canonical_json,
    event_digest,
    validate_event,
)
from hapa_language.sync import (
    HypercoreSidecar,
    PeerSyncError,
    build_card_bundle,
    build_catalog_metadata,
    catalog_entry_from_bundle,
)


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "sidecar" / "hypercore.mjs"


def load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class HypercoreReleaseGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        if cls.node is None:
            raise unittest.SkipTest("Node is not installed")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.origin = self.root / "origin"
        self.peer = self.root / "peer"
        self.origin.mkdir()
        self.peer.mkdir()
        self.origin_sidecar = HypercoreSidecar(self.origin, node_binary=self.node)
        self.peer_sidecar = HypercoreSidecar(self.peer, node_binary=self.node)
        self.server = None

    def tearDown(self):
        if self.server is not None and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(timeout=5)
        if self.server is not None:
            if self.server.stdout is not None:
                self.server.stdout.close()
            if self.server.stderr is not None:
                self.server.stderr.close()
        self.temporary.cleanup()

    def _start_server(self):
        self.server = subprocess.Popen(
            [
                self.node,
                str(SCRIPT),
                "--state-root",
                str(self.origin),
                "serve",
                "--port",
                "0",
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        ready, _, _ = select.select([self.server.stdout], [], [], 15)
        self.assertTrue(ready, "Hypercore server did not announce readiness")
        response = json.loads(self.server.stdout.readline())
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["transport"], "loopback-hypercore-noise")
        return response["port"]

    def _node_request(self, state_root, request):
        completed = subprocess.run(
            [self.node, str(SCRIPT), "--state-root", str(state_root)],
            input=json.dumps(request, sort_keys=True, separators=(",", ":")) + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, completed.stderr)
        return completed.returncode, json.loads(lines[-1])

    def _bundle(self, code, signer, **overrides):
        values = {
            "card": load("data/cards/%s.json" % code),
            "graph": load("data/graph/%s.json" % code),
            "claim_set": load("data/claims/%s.json" % code),
            "source_registry": load("data/source-registry.json"),
            "signer": signer,
            "feed_id": "bundle:%s:origin" % code,
            "actor_id": "curator:loopback-fixture",
            "generated_at": "2026-07-14T00:00:00.000Z",
        }
        values.update(overrides)
        return build_card_bundle(**values)

    @staticmethod
    def _signed_top_level_raw(event, signer, *, reverse=False, whitespace=False):
        value = copy.deepcopy(event)
        keys = sorted(value, reverse=reverse)
        unsigned_keys = [
            key
            for key in keys
            if key not in {"digest", "signature", "signature_status"}
        ]
        separator = ", " if whitespace else ","

        def encode_members(member_keys):
            return "{" + separator.join(
                canonical_json(key) + ":" + canonical_json(value[key])
                for key in member_keys
            ) + "}"

        unsigned_raw = encode_members(unsigned_keys)
        value["digest"] = hashlib.sha256(unsigned_raw.encode("utf-8")).hexdigest()
        value["signature"] = signer.sign(value["digest"].encode("ascii"))
        return encode_members(keys)

    @staticmethod
    def _signed_raw_with_extension_json(event, signer, extension_json):
        value = copy.deepcopy(event)
        keys = sorted(value)

        def encoded_value(key):
            return extension_json if key == "extensions" else canonical_json(value[key])

        unsigned_raw = "{" + ",".join(
            canonical_json(key) + ":" + encoded_value(key)
            for key in keys
            if key not in {"digest", "signature", "signature_status"}
        ) + "}"
        value["digest"] = hashlib.sha256(unsigned_raw.encode("utf-8")).hexdigest()
        value["signature"] = signer.sign(value["digest"].encode("ascii"))
        return "{" + ",".join(
            canonical_json(key) + ":" + encoded_value(key) for key in keys
        ) + "}"

    def test_doctor_reports_exact_real_dependencies(self):
        doctor = self.origin_sidecar.doctor()
        self.assertEqual(doctor["status"], "available")
        self.assertEqual(doctor["dependencies"]["hypercore"]["version"], "11.33.2")
        self.assertEqual(doctor["dependencies"]["hyperswarm"]["version"], "4.17.0")
        self.assertTrue(doctor["features"]["actual_hypercore"])
        self.assertFalse(doctor["features"]["autobase"])
        self.assertFalse(doctor["features"]["hyperbee"])

    def test_stdin_rejects_invalid_utf8_before_command_handling(self):
        request = (
            b'{"command":"feed.init","feed_id":"bundle:must-not-exist",'
            b'"feed_type":"bundle"}\n\xff'
        )
        completed = subprocess.run(
            [self.node, str(SCRIPT), "--state-root", str(self.origin)],
            input=request,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertNotEqual(completed.returncode, 0)
        response = json.loads(completed.stdout.decode("utf-8").splitlines()[-1])
        self.assertEqual(response["error"]["code"], "invalid_utf8")
        self.assertEqual(list(self.origin.iterdir()), [])

    def test_append_scans_full_envelope_and_requires_exact_event_shape(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        self.origin_sidecar.init_feed("bundle:c01:origin", feed_type="bundle")
        valid = self._bundle("c01", signer)

        valid_raw = canonical_json(valid)
        duplicate_payload = valid_raw[:-1] + ',"payload":{"private_note":"smuggled"}}'
        code, response = self._node_request(
            self.origin,
            {
                "command": "feed.append",
                "feed_id": "bundle:c01:origin",
                "event_canonical": duplicate_payload,
            },
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(response["error"]["code"], "duplicate_json_member")
        self.assertEqual(response["error"]["details"], {"path": "$", "key": "payload"})

        duplicate_nested = valid_raw.replace(
            '"kind":"card_bundle"',
            '"kind":"card_bundle","kind":"media"',
            1,
        )
        code, response = self._node_request(
            self.origin,
            {
                "command": "feed.append",
                "feed_id": "bundle:c01:origin",
                "event_canonical": duplicate_nested,
            },
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(response["error"]["code"], "duplicate_json_member")
        self.assertEqual(response["error"]["details"], {"path": "$.payload", "key": "kind"})

        leaked = copy.deepcopy(valid)
        leaked["private_note"] = "must never enter a public feed"
        leaked["digest"] = event_digest(leaked)
        leaked["signature"] = signer.sign(leaked["digest"].encode("ascii"))
        code, response = self._node_request(
            self.origin,
            {
                "command": "feed.append",
                "feed_id": "bundle:c01:origin",
                "event_canonical": canonical_json(leaked),
            },
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(response["error"]["code"], "invalid_event")
        self.assertIn(
            "prohibited_private_field:event.private_note", response["error"]["details"]
        )
        self.assertIn("event_unknown_fields:private_note", response["error"]["details"])

        incomplete = copy.deepcopy(valid)
        incomplete.pop("extensions")
        incomplete["digest"] = event_digest(incomplete)
        incomplete["signature"] = signer.sign(incomplete["digest"].encode("ascii"))
        code, response = self._node_request(
            self.origin,
            {
                "command": "feed.append",
                "feed_id": "bundle:c01:origin",
                "event_canonical": canonical_json(incomplete),
            },
        )
        self.assertNotEqual(code, 0)
        self.assertIn("event_missing_fields:extensions", response["error"]["details"])
        inspected = self.origin_sidecar.inspect(feed_id="bundle:c01:origin")
        self.assertEqual(inspected["feed_length"], 1)

    def test_append_rejects_signed_noncanonical_bytes_before_receipt(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        feed_id = "bundle:canonical:origin"
        self.origin_sidecar.init_feed(feed_id, feed_type="bundle")
        canonical_event = self._bundle("c01", signer, feed_id=feed_id)
        self.assertIn(":0.0", canonical_json(canonical_event))
        noncanonical = (
            self._signed_top_level_raw(canonical_event, signer, reverse=True),
            self._signed_top_level_raw(canonical_event, signer, whitespace=True),
        )

        for raw in noncanonical:
            python_validation = validate_event(
                json.loads(raw), verifier=signer, require_signature=True
            )
            self.assertFalse(python_validation.ok)
            self.assertIn("event_digest_mismatch", python_validation.errors)
            self.assertIn("signature_invalid", python_validation.errors)
            code, response = self._node_request(
                self.origin,
                {
                    "command": "feed.append",
                    "feed_id": feed_id,
                    "event_canonical": raw,
                },
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(response["error"]["code"], "invalid_event")
            self.assertIn("event_not_canonical", response["error"]["details"])
            self.assertIn("event_digest_mismatch", response["error"]["details"])
            self.assertIn("event_signature_invalid", response["error"]["details"])
            self.assertNotIn("receipt", response)
            self.assertEqual(
                self.origin_sidecar.inspect(feed_id=feed_id)["feed_length"], 1
            )

        appended = self.origin_sidecar.append(feed_id, canonical_event)
        self.assertEqual(appended["receipt"]["block_index"], 1)
        self.assertEqual(appended["receipt"]["feed_length"], 2)
        verified = self.origin_sidecar.verify(feed_id=feed_id)
        self.assertEqual(verified["status"], "verified")

    def test_canonical_edge_values_round_trip_without_jsonl_or_integer_loss(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        feed_id = "bundle:canonical-edge-values:origin"
        self.origin_sidecar.init_feed(feed_id, feed_type="bundle")
        event = self._bundle("c01", signer, feed_id=feed_id)
        event["extensions"] = {
            "canonical_edge_values": {
                "unicode_keys": {
                    "\ue000": "private-use BMP",
                    "𐀀": "supplementary plane",
                    "a\u0301": "combining sequence",
                },
                "jsonl_separators": "NEL=\u0085 LS=\u2028 PS=\u2029",
                "numbers": [
                    -0.0,
                    0,
                    0.0,
                    1e-5,
                    1e-4,
                    1e15,
                    1e16,
                    2**53 + 1,
                    2**63 - 1,
                    10**100,
                ],
                "nested": [{"escaped": "\\u0061", "literal": "a"}, [[], {}]],
            }
        }
        event["digest"] = event_digest(event)
        event["signature"] = signer.sign(event["digest"].encode("ascii"))

        validation = validate_event(event, verifier=signer, require_signature=True)
        self.assertTrue(validation.ok, validation.errors)
        appended = self.origin_sidecar.append(feed_id, event)
        self.assertEqual(appended["receipt"]["block_index"], 1)
        self.assertEqual(
            self.origin_sidecar.verify(feed_id=feed_id)["status"], "verified"
        )
        inspected = self.origin_sidecar.inspect(feed_id=feed_id)
        returned = inspected["blocks"][1]["value"]
        self.assertEqual(canonical_json(returned), canonical_json(event))

    def test_unpaired_surrogates_are_rejected_but_supplementary_scalar_passes(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        feed_id = "bundle:unicode-scalars:origin"
        self.origin_sidecar.init_feed(feed_id, feed_type="bundle")
        base = self._bundle("c01", signer, feed_id=feed_id)

        for escape in ("\\ud800", "\\udc00"):
            raw = self._signed_raw_with_extension_json(
                base,
                signer,
                '{"surrogate":"%s"}' % escape,
            )
            with self.assertRaises(UnicodeEncodeError):
                event_digest(json.loads(raw))
            code, response = self._node_request(
                self.origin,
                {
                    "command": "feed.append",
                    "feed_id": feed_id,
                    "event_canonical": raw,
                },
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(response["error"]["code"], "invalid_unicode_scalar")
            self.assertNotIn("receipt", response)
            self.assertEqual(
                self.origin_sidecar.inspect(feed_id=feed_id)["feed_length"], 1
            )

        valid = copy.deepcopy(base)
        valid["extensions"] = {"supplementary_scalar": "𐀀"}
        valid["digest"] = event_digest(valid)
        valid["signature"] = signer.sign(valid["digest"].encode("ascii"))
        appended = self.origin_sidecar.append(feed_id, valid)
        self.assertEqual(appended["receipt"]["block_index"], 1)
        returned = self.origin_sidecar.inspect(feed_id=feed_id)["blocks"][1][
            "value"
        ]
        self.assertEqual(canonical_json(returned), canonical_json(valid))

    def test_idempotent_retry_returns_the_immutable_original_receipt(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        feed_id = "bundle:idempotent-receipt:origin"
        self.origin_sidecar.init_feed(feed_id, feed_type="bundle")
        first = self._bundle("c01", signer, feed_id=feed_id)
        first_append = self.origin_sidecar.append(feed_id, first)
        second = self._bundle(
            "c01",
            signer,
            feed_id=feed_id,
            generated_at="2026-07-14T00:01:00.000Z",
            feed_sequence=1,
            previous_digest=first["digest"],
        )
        second_append = self.origin_sidecar.append(feed_id, second)
        retried = self.origin_sidecar.append(feed_id, first)

        self.assertEqual(second_append["receipt"]["feed_length"], 3)
        self.assertTrue(retried["idempotent"])
        self.assertEqual(retried["receipt"], first_append["receipt"])
        self.assertEqual(retried["receipt"]["feed_length"], 2)
        self.assertEqual(
            self.origin_sidecar.inspect(feed_id=feed_id)["feed_length"], 3
        )

    def test_append_enforces_aggregate_consent_and_exact_feed_contracts(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        aggregate_feed = "bundle:aggregate:origin"
        self.origin_sidecar.init_feed(aggregate_feed, feed_type="bundle")
        aggregate = self._bundle("c01", signer, feed_id=aggregate_feed)
        aggregate["privacy_class"] = "aggregate_research"
        aggregate["export_class"] = "consented_aggregate"
        aggregate["digest"] = event_digest(aggregate)
        aggregate["signature"] = signer.sign(aggregate["digest"].encode("ascii"))
        code, response = self._node_request(
            self.origin,
            {
                "command": "feed.append",
                "feed_id": aggregate_feed,
                "event_canonical": canonical_json(aggregate),
            },
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(response["error"]["code"], "invalid_event")
        self.assertIn("aggregate_consent_required", response["error"]["details"])
        self.assertIn(
            "aggregate_cohort_safety_required", response["error"]["details"]
        )
        self.assertEqual(
            self.origin_sidecar.inspect(feed_id=aggregate_feed)["feed_length"], 1
        )

        expected_contract_errors = {
            "feed_event_type_mismatch",
            "feed_aggregate_type_mismatch",
            "feed_payload_kind_mismatch",
            "feed_payload_schema_mismatch",
        }
        for feed_type in ("catalog", "media"):
            feed_id = "%s:contract:origin" % feed_type
            self.origin_sidecar.init_feed(feed_id, feed_type=feed_type)
            mismatched = self._bundle("c01", signer, feed_id=feed_id)
            code, response = self._node_request(
                self.origin,
                {
                    "command": "feed.append",
                    "feed_id": feed_id,
                    "event_canonical": canonical_json(mismatched),
                },
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(response["error"]["code"], "invalid_event")
            self.assertTrue(
                expected_contract_errors.issubset(response["error"]["details"])
            )
            self.assertEqual(
                self.origin_sidecar.inspect(feed_id=feed_id)["feed_length"], 1
            )

    def test_symlinked_origin_feed_path_is_denied_before_write(self):
        outside_state = self.root / "outside-state-root"
        outside_state.mkdir()
        linked_state = self.root / "linked-state-root"
        linked_state.symlink_to(outside_state, target_is_directory=True)
        linked_adapter = HypercoreSidecar(linked_state, node_binary=self.node)
        with self.assertRaisesRegex(PeerSyncError, "unsafe_path"):
            linked_adapter.init_feed("bundle:root-symlink", feed_type="bundle")
        self.assertEqual(list(outside_state.iterdir()), [])

        state = self.root / "symlink-origin"
        origin_root = state / "hypercore" / "origin"
        outside = self.root / "outside-origin"
        origin_root.mkdir(parents=True)
        outside.mkdir()
        feed_id = "bundle:symlink-attempt"
        storage_name = hashlib.sha256(feed_id.encode("utf-8")).hexdigest()
        (origin_root / storage_name).symlink_to(outside, target_is_directory=True)
        adapter = HypercoreSidecar(state, node_binary=self.node)
        with self.assertRaisesRegex(PeerSyncError, "unsafe_path"):
            adapter.init_feed(feed_id, feed_type="bundle")
        self.assertEqual(list(outside.iterdir()), [])

    def test_two_process_sparse_selected_partial_resume_and_digest(self):
        signer = IdentitySidecar(self.origin, node_binary=self.node)
        feed_a = self.origin_sidecar.init_feed("bundle:c01:origin", feed_type="bundle")
        feed_b = self.origin_sidecar.init_feed("bundle:c02:origin", feed_type="bundle")

        first = self._bundle(
            "c01",
            signer,
            media=[
                {
                    "digest": "a" * 64,
                    "media_type": "audio/wav",
                    "required": False,
                    "available": True,
                    "license": "fixture-only",
                    "fallback": "Text-only contrast remains usable.",
                }
            ],
        )
        first_append = self.origin_sidecar.append("bundle:c01:origin", first)
        second = self._bundle(
            "c01",
            signer,
            generated_at="2026-07-14T00:02:00.000Z",
            feed_sequence=1,
            previous_digest=first["digest"],
        )
        second_append = self.origin_sidecar.append("bundle:c01:origin", second)
        unselected = self._bundle("c02", signer)
        unselected_append = self.origin_sidecar.append("bundle:c02:origin", unselected)

        catalog = self.origin_sidecar.init_feed("catalog:origin", feed_type="catalog")
        catalog_event = build_catalog_metadata(
            [
                catalog_entry_from_bundle(
                    second,
                    feed_key=feed_a["feed_key"],
                    block_index=second_append["receipt"]["block_index"],
                    feed_length=second_append["receipt"]["feed_length"],
                ),
                catalog_entry_from_bundle(
                    unselected,
                    feed_key=feed_b["feed_key"],
                    block_index=unselected_append["receipt"]["block_index"],
                    feed_length=unselected_append["receipt"]["feed_length"],
                ),
            ],
            signer=signer,
            feed_id="catalog:origin",
            actor_id="curator:loopback-fixture",
            generated_at="2026-07-14T00:03:00.000Z",
        )
        catalog_append = self.origin_sidecar.append("catalog:origin", catalog_event)
        self.assertEqual(first_append["receipt"]["block_index"], 1)
        self.assertEqual(second_append["receipt"]["block_index"], 2)

        port = self._start_server()

        symlink_peer = self.root / "symlink-peer"
        replica_root = symlink_peer / "hypercore" / "replicas"
        replica_outside = self.root / "outside-replica"
        replica_root.mkdir(parents=True)
        replica_outside.mkdir()
        (replica_root / feed_a["feed_key"]).symlink_to(
            replica_outside, target_is_directory=True
        )
        unsafe_peer = HypercoreSidecar(symlink_peer, node_binary=self.node)
        with self.assertRaisesRegex(PeerSyncError, "unsafe_path"):
            unsafe_peer.sync_select(
                host="127.0.0.1",
                port=port,
                selections=[{"feed_key": feed_a["feed_key"], "blocks": [1]}],
            )
        self.assertEqual(list(replica_outside.iterdir()), [])

        desired = [
            {
                "index": 1,
                "event_id": first["event_id"],
                "digest": first["digest"],
            },
            {
                "index": 2,
                "event_id": second["event_id"],
                "digest": second["digest"],
            },
        ]
        descendant_only = self.peer_sidecar.sync_select(
            host="127.0.0.1",
            port=port,
            selections=[{"feed_key": feed_a["feed_key"], "blocks": [desired[1]]}],
            max_blocks=1,
        )
        selected = descendant_only["selections"][0]
        self.assertEqual(descendant_only["status"], "partial")
        self.assertEqual(selected["downloaded_blocks"], [0, 2])
        self.assertEqual(selected["remaining_blocks"], [])
        self.assertEqual(selected["unverified_blocks"], [2])
        self.assertEqual(selected["missing_ancestry"], {"2": [1]})
        self.assertEqual(selected["receipts"], [])
        first_inspect = self.peer_sidecar.inspect(feed_key=feed_a["feed_key"])
        self.assertEqual(first_inspect["available_blocks"], [0, 2])
        self.assertEqual(first_inspect["missing_blocks"], [1])
        ancestry_pending = self.peer_sidecar.verify(feed_key=feed_a["feed_key"])
        self.assertEqual(ancestry_pending["status"], "partial")
        self.assertEqual(ancestry_pending["verified_blocks"], [0])
        self.assertEqual(ancestry_pending["unverified_blocks"], [2])

        resumed = self.peer_sidecar.sync_select(
            host="127.0.0.1",
            port=port,
            selections=[{"feed_key": feed_a["feed_key"], "blocks": desired}],
            max_blocks=1,
        )
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["selections"][0]["downloaded_blocks"], [1])
        self.assertEqual(resumed["selections"][0]["unverified_blocks"], [])
        self.assertEqual(resumed["selections"][0]["missing_media"], ["a" * 64])
        receipts = resumed["selections"][0]["receipts"]
        self.assertEqual(receipts[-1]["digest"], second["digest"])
        self.assertEqual(receipts[-1]["event_id"], second["event_id"])

        catalog_sync = self.peer_sidecar.sync_select(
            host="127.0.0.1",
            port=port,
            selections=[
                {
                    "feed_key": catalog["feed_key"],
                    "blocks": [
                        {
                            "index": catalog_append["receipt"]["block_index"],
                            "event_id": catalog_event["event_id"],
                            "digest": catalog_event["digest"],
                        }
                    ],
                }
            ],
        )
        self.assertEqual(catalog_sync["status"], "complete")
        self.assertIn(feed_a["feed_key"], catalog_sync["local_feed_keys"])
        self.assertIn(catalog["feed_key"], catalog_sync["local_feed_keys"])
        self.assertNotIn(feed_b["feed_key"], catalog_sync["local_feed_keys"])
        with self.assertRaises(PeerSyncError):
            self.peer_sidecar.inspect(feed_key=feed_b["feed_key"])

        verified = self.peer_sidecar.verify(feed_key=feed_a["feed_key"])
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["verified_blocks"], [0, 1, 2])

        with self.assertRaisesRegex(PeerSyncError, "digest_mismatch"):
            self.peer_sidecar.sync_select(
                host="127.0.0.1",
                port=port,
                selections=[
                    {
                        "feed_key": feed_a["feed_key"],
                        "blocks": [{"index": 2, "digest": "f" * 64}],
                    }
                ],
            )
        cleared = self.peer_sidecar.inspect(feed_key=feed_a["feed_key"])
        self.assertEqual(cleared["missing_blocks"], [2])
        repaired = self.peer_sidecar.sync_select(
            host="127.0.0.1",
            port=port,
            selections=[{"feed_key": feed_a["feed_key"], "blocks": desired}],
        )
        self.assertEqual(repaired["selections"][0]["downloaded_blocks"], [2])


if __name__ == "__main__":
    unittest.main()
