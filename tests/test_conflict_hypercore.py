import copy
import json
import select
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hapa_language.domain.conflicts import create_lineage_action
from hapa_language.events import (
    IdentitySidecar,
    canonical_json,
    event_digest,
    payload_digest,
    sha256_hex,
)
from hapa_language.sync import (
    HypercoreSidecar,
    PeerSyncError,
    build_artifact_lineage_event,
    reconstruct_artifact_lineage,
)


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "sidecar/hypercore.mjs"
FIXTURE = json.loads(
    (ROOT / "tests/fixtures/conflicts/artifact-refs.json").read_text(encoding="utf-8")
)
LEARNER_ADDRESS_SENTENCES = (
    "Learner Alice said her home address is 123 Example Street.",
    "The learner lives at 123 Main Street near the blue school.",
)


class ConflictHypercoreTests(unittest.TestCase):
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
        self.signer = IdentitySidecar(self.origin, node_binary=self.node)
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

    def _action(self, suffix, result):
        return create_lineage_action(
            action_id="urn:hapa:language:lineage-action:" + suffix,
            action="fork",
            actor_ref={"actor_id": "actor:hypercore-fixture", "key_id": self.signer.key_id},
            card_id="C01",
            card_version="1.0.0",
            inputs=[FIXTURE["refs"]["root"]],
            result=result,
            expected_heads=[FIXTURE["refs"]["root"]],
            occurred_at="2026-07-15T00:00:00Z",
        )

    def _resign_lineage_event(self, event):
        action = event["payload"]["action"]
        action["request_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in action.items()
                    if key != "request_digest"
                }
            )
        )
        receipt = event["payload"]
        receipt["receipt_id"] = (
            "urn:hapa:language:lineage-receipt:" + action["request_digest"]
        )
        receipt["receipt_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in receipt.items()
                    if key != "receipt_digest"
                }
            )
        )
        event["event_id"] = (
            "urn:hapa:language:event:artifact-lineage:"
            + receipt["receipt_digest"]
        )
        event["payload_digest"] = payload_digest(receipt)
        event["digest"] = event_digest(event)
        event["signature"] = self.signer.sign(event["digest"].encode("ascii"))

    def _raw_node_command(self, request):
        completed = subprocess.run(
            [self.node, str(SCRIPT), "--state-root", str(self.origin)],
            input=canonical_json(request) + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        return completed, json.loads(lines[0])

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
        return response["port"]

    def test_lineage_feed_two_peer_receipts_and_projection_converge(self):
        feed_id = "lineage:fixture:origin"
        initialized = self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
        first = build_artifact_lineage_event(
            action=self._action("branch-a", FIXTURE["refs"]["branch_a"]),
            signer=self.signer,
            feed_id=feed_id,
        )
        first_append = self.origin_sidecar.append(feed_id, first)
        second = build_artifact_lineage_event(
            action=self._action("branch-b", FIXTURE["refs"]["branch_b"]),
            signer=self.signer,
            feed_id=feed_id,
            feed_sequence=1,
            previous_digest=first["digest"],
        )
        second_append = self.origin_sidecar.append(feed_id, second)
        self.assertEqual(first_append["receipt"]["block_index"], 1)
        self.assertEqual(second_append["receipt"]["block_index"], 2)
        self.assertEqual(self.origin_sidecar.verify(feed_id=feed_id)["status"], "verified")
        origin_events = [
            item["value"]
            for item in self.origin_sidecar.inspect(feed_id=feed_id)["blocks"][1:]
        ]

        port = self._start_server()
        transfer = self.peer_sidecar.sync_select(
            host="127.0.0.1",
            port=port,
            selections=[
                {
                    "feed_key": initialized["feed_key"],
                    "blocks": [
                        {"index": 1, "event_id": first["event_id"], "digest": first["digest"]},
                        {"index": 2, "event_id": second["event_id"], "digest": second["digest"]},
                    ],
                }
            ],
        )
        self.assertEqual(transfer["status"], "complete")
        self.assertEqual(transfer["selections"][0]["missing_media"], [])
        self.assertEqual(self.peer_sidecar.verify(feed_key=initialized["feed_key"])["status"], "verified")

        peer_events = [
            item["value"]
            for item in self.peer_sidecar.inspect(feed_key=initialized["feed_key"])["blocks"][1:]
        ]
        self.assertEqual(canonical_json(origin_events), canonical_json(peer_events))
        kwargs = {
            "trust": {self.signer.key_id: "trusted"},
            "verifier": self.signer,
            "available_artifacts": [FIXTURE["refs"]["root"]],
        }
        origin_projection = reconstruct_artifact_lineage(origin_events, **kwargs)
        peer_projection = reconstruct_artifact_lineage(list(reversed(peer_events)), **kwargs)
        self.assertEqual(canonical_json(origin_projection), canonical_json(peer_projection))
        self.assertEqual(origin_projection["status"], "conflicted")
        self.assertEqual(len(origin_projection["projection"]["conflicts"]), 1)

    def test_direct_sidecar_rejects_resigned_non_exact_lineage_payload(self):
        feed_id = "lineage:fixture:malformed"
        self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
        malformed = build_artifact_lineage_event(
            action=self._action("malformed", FIXTURE["refs"]["branch_a"]),
            signer=self.signer,
            feed_id=feed_id,
        )
        malformed = copy.deepcopy(malformed)
        action = malformed["payload"]["action"]
        action["unexpected_merge_wrapper"] = {"strategy": "presentation_mvr"}
        action["request_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in action.items()
                    if key != "request_digest"
                }
            )
        )
        receipt = malformed["payload"]
        receipt["receipt_id"] = (
            "urn:hapa:language:lineage-receipt:" + action["request_digest"]
        )
        receipt["receipt_digest"] = sha256_hex(
            canonical_json(
                {
                    key: value
                    for key, value in receipt.items()
                    if key != "receipt_digest"
                }
            )
        )
        malformed["event_id"] = (
            "urn:hapa:language:event:artifact-lineage:" + receipt["receipt_digest"]
        )
        malformed["payload_digest"] = payload_digest(receipt)
        malformed["digest"] = event_digest(malformed)
        malformed["signature"] = self.signer.sign(malformed["digest"].encode("ascii"))

        with self.assertRaises(PeerSyncError):
            self.origin_sidecar.append(feed_id, malformed)

    def test_direct_sidecar_rejects_adversarial_lineage_boundary_variants(self):
        refs = FIXTURE["refs"]
        common = {
            "actor_ref": {
                "actor_id": "actor:hypercore-adversarial",
                "key_id": self.signer.key_id,
            },
            "card_id": "C01",
            "card_version": "1.0.0",
            "occurred_at": "2026-07-15T00:00:00Z",
        }

        def fork_action(suffix):
            return create_lineage_action(
                action_id="urn:hapa:language:lineage-action:" + suffix,
                action="fork",
                inputs=[refs["root"]],
                result=refs["branch_a"],
                expected_heads=[refs["root"]],
                **common,
            )

        def event_for(action, feed_id):
            return build_artifact_lineage_event(
                action=action,
                signer=self.signer,
                feed_id=feed_id,
            )

        variants = []
        for label in (
            "actor",
            "card",
            "artifact",
            "extensions",
            "timestamp",
            "envelope",
            "schema",
            "status",
            "aggregate",
            "optional",
            "event-id",
        ):
            feed_id = "lineage:fixture:adversarial:" + label
            event = event_for(fork_action("adversarial-" + label), feed_id)
            action = event["payload"]["action"]
            if label == "actor":
                action["actor_ref"]["actor_id"] = "\u0085"
                event["actor_id"] = "\u0085"
            elif label == "card":
                action["card_id"] = "\ufeff"
                event["aggregate_id"] = "\ufeff"
            elif label == "artifact":
                action["inputs"][0]["artifact_id"] = "\u0085"
                action["expected_heads"][0]["artifact_id"] = "\u0085"
            elif label == "extensions":
                action["extensions"] = {
                    "x-innocent": {
                        "content": "private learner sentence",
                        "bytes_as_text": "private learner sentence",
                    }
                }
            elif label == "timestamp":
                event["occurred_at"] = "2026-07-15T00:00:01Z"
            elif label == "envelope":
                event["unexpected_envelope_payload"] = {"signed": True}
            elif label == "schema":
                event["schema_version"] = "hapa.language.future"
            elif label == "status":
                event["signature_status"] = "signed"
            elif label == "aggregate":
                event["aggregate_version"] = 2
            elif label == "optional":
                event["actor_pseudonym"] = {"not": "a string"}
            self._resign_lineage_event(event)
            if label == "event-id":
                event["event_id"] = (
                    "urn:hapa:language:event:artifact-lineage:" + "f" * 64
                )
                event["digest"] = event_digest(event)
                event["signature"] = self.signer.sign(
                    event["digest"].encode("ascii")
                )
            variants.append((label, feed_id, event))

        scope_action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:adversarial-scope",
            action="supersede",
            inputs=[refs["root"]],
            result=refs["same_v2"],
            expected_heads=[refs["root"]],
            scope={
                "languages": ["ja"],
                "regions": [],
                "communities": ["fixture-community"],
                "age_groups": [],
                "registers": ["informal"],
                "interaction_contexts": ["fixture"],
                "media": ["text"],
                "time": {"start": None, "end": None},
            },
            **common,
        )
        scope_feed = "lineage:fixture:adversarial:scope"
        scope_event = event_for(scope_action, scope_feed)
        scope_event["payload"]["action"]["scope"]["communities"] = ["\ufeff"]
        self._resign_lineage_event(scope_event)
        variants.append(("scope", scope_feed, scope_event))

        presentation_action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:adversarial-section",
            action="merge",
            strategy="presentation_mvr",
            inputs=[refs["root"], refs["branch_a"]],
            result=None,
            expected_heads=[refs["root"], refs["branch_a"]],
            presentation={"collapsed_sections": ["sources"]},
            **common,
        )
        section_feed = "lineage:fixture:adversarial:section"
        section_event = event_for(presentation_action, section_feed)
        section_event["payload"]["action"]["presentation"]["collapsed_sections"] = ["\ufeff"]
        self._resign_lineage_event(section_event)
        variants.append(("section", section_feed, section_event))

        unsorted_action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:adversarial-unsorted",
            action="merge",
            strategy="explicit_synthesis",
            inputs=[refs["root"], refs["branch_a"]],
            result=refs["synthesis"],
            expected_heads=[refs["root"], refs["branch_a"]],
            **common,
        )
        unsorted_feed = "lineage:fixture:adversarial:unsorted"
        unsorted_event = event_for(unsorted_action, unsorted_feed)
        unsorted_event["payload"]["action"]["inputs"].reverse()
        unsorted_event["payload"]["action"]["expected_heads"].reverse()
        self._resign_lineage_event(unsorted_event)
        variants.append(("unsorted", unsorted_feed, unsorted_event))

        for label, feed_id, event in variants:
            with self.subTest(label=label):
                self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
                with self.assertRaisesRegex(PeerSyncError, "invalid_event"):
                    self.origin_sidecar.append(feed_id, event)
                inspected = self.origin_sidecar.inspect(feed_id=feed_id)
                self.assertEqual(len(inspected["blocks"]), 1)

    def test_node_public_label_length_counts_unicode_scalars_like_python_and_schema(self):
        accepted_feed = "lineage:fixture:unicode-length:accepted"
        self.origin_sidecar.init_feed(accepted_feed, feed_type="lineage")
        accepted_action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:unicode-length-accepted",
            action="supersede",
            actor_ref={"actor_id": "actor:unicode-length", "key_id": self.signer.key_id},
            card_id="C01",
            card_version="1.0.0",
            inputs=[FIXTURE["refs"]["root"]],
            result=FIXTURE["refs"]["same_v2"],
            expected_heads=[FIXTURE["refs"]["root"]],
            occurred_at="2026-07-15T00:00:00Z",
            scope={
                "languages": ["ja"],
                "regions": [],
                "communities": ["🙂" * 256],
                "age_groups": [],
                "registers": [],
                "interaction_contexts": [],
                "media": ["text"],
                "time": {"start": None, "end": None},
            },
        )
        accepted_event = build_artifact_lineage_event(
            action=accepted_action,
            signer=self.signer,
            feed_id=accepted_feed,
        )
        accepted = self.origin_sidecar.append(accepted_feed, accepted_event)
        self.assertEqual(accepted["receipt"]["block_index"], 1)

        rejected_feed = "lineage:fixture:unicode-length:rejected"
        self.origin_sidecar.init_feed(rejected_feed, feed_type="lineage")
        rejected_event = build_artifact_lineage_event(
            action=accepted_action,
            signer=self.signer,
            feed_id=rejected_feed,
        )
        rejected_event["payload"]["action"]["scope"]["communities"] = ["🙂" * 257]
        self._resign_lineage_event(rejected_event)
        with self.assertRaisesRegex(PeerSyncError, "invalid_event"):
            self.origin_sidecar.append(rejected_feed, rejected_event)
        self.assertEqual(
            len(self.origin_sidecar.inspect(feed_id=rejected_feed)["blocks"]),
            1,
        )

    def test_raw_node_rejects_prose_and_surrogate_card_ids_without_echo(self):
        for index, sentence in enumerate(LEARNER_ADDRESS_SENTENCES):
            with self.subTest(kind="prose", index=index):
                feed_id = "lineage:fixture:private-card:%d" % index
                self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
                event = build_artifact_lineage_event(
                    action=self._action(
                        "private-card-%d" % index,
                        FIXTURE["refs"]["branch_a"],
                    ),
                    signer=self.signer,
                    feed_id=feed_id,
                )
                event["payload"]["action"]["card_id"] = sentence
                event["aggregate_id"] = sentence
                self._resign_lineage_event(event)
                completed, response = self._raw_node_command(
                    {
                        "command": "feed.append",
                        "feed_id": feed_id,
                        "event_canonical": canonical_json(event),
                    }
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual(response["error"]["code"], "invalid_event")
                self.assertIn(
                    "lineage_card_id_invalid",
                    response["error"].get("details", []),
                )
                self.assertNotIn(sentence, canonical_json(response))
                self.assertEqual(
                    len(self.origin_sidecar.inspect(feed_id=feed_id)["blocks"]),
                    1,
                )

        feed_id = "lineage:fixture:surrogate-card"
        self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
        event = build_artifact_lineage_event(
            action=self._action("surrogate-card", FIXTURE["refs"]["branch_a"]),
            signer=self.signer,
            feed_id=feed_id,
        )
        event["payload"]["action"]["card_id"] = "\ud800"
        event["aggregate_id"] = "\ud800"
        escaped_event = json.dumps(
            event,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        completed, response = self._raw_node_command(
            {
                "command": "feed.append",
                "feed_id": feed_id,
                "event_canonical": escaped_event,
            }
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(response["error"]["code"], "invalid_unicode_scalar")
        self.assertNotIn("\\ud800", json.dumps(response, ensure_ascii=True))
        self.assertEqual(
            len(self.origin_sidecar.inspect(feed_id=feed_id)["blocks"]),
            1,
        )

    def test_raw_node_rejects_all_lineage_optional_metadata_without_echo(self):
        cases = (
            ("actor_pseudonym", "actor:public-alias"),
            ("correlation_id", "HAPA_PRIVATE_CANARY_CORRELATION_001"),
            (
                "correlation_id",
                "learner said a private sentence that is not an identifier",
            ),
            ("correlation_id", "c" * 4096),
            ("causation_id", "urn:hapa:language:event:cause"),
        )
        for index, (field, value) in enumerate(cases):
            with self.subTest(field=field, index=index):
                feed_id = "lineage:fixture:metadata:%d" % index
                self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
                event = build_artifact_lineage_event(
                    action=self._action("metadata-%d" % index, FIXTURE["refs"]["branch_a"]),
                    signer=self.signer,
                    feed_id=feed_id,
                )
                event[field] = value
                event["digest"] = event_digest(event)
                event["signature"] = self.signer.sign(
                    event["digest"].encode("ascii")
                )
                completed, response = self._raw_node_command(
                    {
                        "command": "feed.append",
                        "feed_id": feed_id,
                        "event_canonical": canonical_json(event),
                    }
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertFalse(response["ok"])
                self.assertEqual(response["error"]["code"], "invalid_event")
                self.assertIn(
                    "lineage_event_metadata_denied:" + field,
                    response["error"].get("details", []),
                )
                self.assertNotIn(value, canonical_json(response))
                self.assertEqual(
                    len(self.origin_sidecar.inspect(feed_id=feed_id)["blocks"]), 1
                )

    def test_direct_sidecar_accepts_every_exact_lineage_action_shape(self):
        refs = FIXTURE["refs"]
        common = {
            "actor_ref": {
                "actor_id": "actor:hypercore-fixture",
                "key_id": self.signer.key_id,
            },
            "card_id": "C01",
            "card_version": "1.0.0",
            "occurred_at": "2026-07-15T00:00:00.000001Z",
        }
        cases = [
            {
                "action": "fork",
                "inputs": [refs["root"]],
                "result": refs["branch_a"],
                "expected_heads": [refs["root"]],
            },
            {
                "action": "cite",
                "inputs": [refs["evidence"]],
                "result": None,
                "expected_heads": [],
            },
            {
                "action": "merge",
                "strategy": "explicit_synthesis",
                "inputs": [refs["root"], refs["branch_a"]],
                "result": refs["synthesis"],
                "expected_heads": [refs["root"], refs["branch_a"]],
            },
            {
                "action": "merge",
                "strategy": "presentation_mvr",
                "inputs": [refs["root"], refs["branch_a"]],
                "result": None,
                "expected_heads": [refs["root"], refs["branch_a"]],
                "presentation": {
                    "card_form": "detail",
                    "density": "compact",
                    "collapsed_sections": ["sources"],
                    "media_visibility": "auto",
                },
            },
            {
                "action": "supersede",
                "inputs": [refs["root"]],
                "result": refs["same_v2"],
                "expected_heads": [refs["root"]],
                "scope": {
                    "languages": ["ja"],
                    "regions": [],
                    "communities": ["fixture-community"],
                    "age_groups": [],
                    "registers": ["informal"],
                    "interaction_contexts": ["fixture"],
                    "media": ["text"],
                    "time": {
                        "start": "2026-07-15T00:00:00.000001Z",
                        "end": "2026-07-15T00:00:00.000002Z",
                    },
                },
            },
            {
                "action": "retract",
                "inputs": [refs["branch_a"]],
                "result": None,
                "expected_heads": [refs["branch_a"]],
            },
            {
                "action": "withdraw",
                "inputs": [refs["branch_a"]],
                "result": None,
                "expected_heads": [refs["branch_a"]],
                "withdrawal": {
                    "reason_code": "origin_request",
                    "protected_payload_retained": False,
                    "media_access": "withdraw_where_possible",
                    "replicated_bytes": "may_remain",
                },
            },
            {
                "action": "compensate",
                "inputs": [],
                "result": None,
                "expected_heads": [],
                "compensates_action_id": "urn:hapa:language:lineage-action:prior",
            },
        ]
        for index, case in enumerate(cases):
            action = create_lineage_action(
                action_id="urn:hapa:language:lineage-action:shape-%d" % index,
                **common,
                **case,
            )
            feed_id = "lineage:fixture:shape-%d" % index
            self.origin_sidecar.init_feed(feed_id, feed_type="lineage")
            event = build_artifact_lineage_event(
                action=action,
                signer=self.signer,
                feed_id=feed_id,
            )
            appended = self.origin_sidecar.append(feed_id, event)
            self.assertEqual(appended["receipt"]["block_index"], 1)


if __name__ == "__main__":
    unittest.main()
