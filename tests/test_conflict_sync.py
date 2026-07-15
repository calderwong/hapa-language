import base64
import copy
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.events import canonical_json, event_digest, payload_digest, sha256_hex
from hapa_language.sync import (
    PeerSyncError,
    build_artifact_lineage_event,
    reconstruct_artifact_lineage,
)
from hapa_language.domain.conflicts import create_lineage_action
from hapa_language.sync_runtime import PeerSyncRuntime


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads(
    (ROOT / "tests/fixtures/conflicts/artifact-refs.json").read_text(encoding="utf-8")
)
LEARNER_ADDRESS_SENTENCES = (
    "Learner Alice said her home address is 123 Example Street.",
    "The learner lives at 123 Main Street near the blue school.",
)


class FixtureSigner:
    def __init__(self, key_id, secret):
        self.key_id = key_id
        self.secret = secret

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return base64.b64encode(hmac.new(self.secret, message, hashlib.sha256).digest()).decode()

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and hmac.compare_digest(self.sign(message), signature)


class ConflictSyncTests(unittest.TestCase):
    def setUp(self):
        self.refs = copy.deepcopy(FIXTURE["refs"])
        self.signer_a = FixtureSigner("fixture:origin-a", b"origin-a")
        self.signer_b = FixtureSigner("fixture:origin-b", b"origin-b")

    def action(self, suffix, signer, result, *, extensions=None):
        return create_lineage_action(
            action_id="urn:hapa:language:lineage-action:" + suffix,
            action="fork",
            actor_ref={"actor_id": "actor:" + suffix, "key_id": signer.key_id},
            card_id="C01",
            card_version="1.0.0",
            inputs=[self.refs["root"]],
            result=result,
            expected_heads=[self.refs["root"]],
            occurred_at="2026-07-15T00:00:00Z",
            extensions=extensions,
        )

    def event(self, suffix, signer, result, feed_id):
        return build_artifact_lineage_event(
            action=self.action(suffix, signer, result),
            signer=signer,
            feed_id=feed_id,
        )

    def resign_envelope(self, event, signer):
        event["digest"] = event_digest(event)
        event["signature"] = signer.sign(event["digest"].encode("ascii"))

    def resign_lineage_payload(self, event, signer):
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
        self.resign_envelope(event, signer)

    def test_two_origin_feeds_converge_with_visible_conflict(self):
        first = self.event("branch-a", self.signer_a, self.refs["branch_a"], "lineage:origin-a")
        second = self.event("branch-b", self.signer_b, self.refs["branch_b"], "lineage:origin-b")
        trust = {self.signer_a.key_id: "trusted", self.signer_b.key_id: "trusted"}
        verifiers = {self.signer_a.key_id: self.signer_a, self.signer_b.key_id: self.signer_b}
        forward = reconstruct_artifact_lineage(
            [first, second],
            trust=trust,
            verifier=verifiers,
            available_artifacts=[self.refs["root"]],
        )
        reverse = reconstruct_artifact_lineage(
            [second, first],
            trust=trust,
            verifier=verifiers,
            available_artifacts=[self.refs["root"]],
        )
        self.assertEqual(canonical_json(forward), canonical_json(reverse))
        self.assertEqual(forward["status"], "conflicted")
        self.assertEqual(len(forward["projection"]["conflicts"]), 1)
        self.assertEqual(forward["transport_quarantine"], [])

    def test_event_and_feed_position_collisions_quarantine_every_candidate(self):
        first = self.event("branch-a", self.signer_a, self.refs["branch_a"], "lineage:origin-a")
        second = copy.deepcopy(first)
        second["feed_id"] = "lineage:origin-b"
        self.resign_envelope(second, self.signer_a)
        event_collision = reconstruct_artifact_lineage(
            [second, first],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(event_collision["accepted_event_ids"], [])
        self.assertEqual(len(event_collision["transport_quarantine"]), 2)
        self.assertTrue(
            all(
                item["reason"] == "event_identity_conflict"
                for item in event_collision["transport_quarantine"]
            )
        )
        self.assertTrue(
            all(
                set(item["errors"]) == {"event_id_digest_collision"}
                for item in event_collision["transport_quarantine"]
            )
        )

        position_first = self.event(
            "position-a",
            self.signer_a,
            self.refs["branch_a"],
            "lineage:shared-position",
        )
        position_second = self.event(
            "position-b",
            self.signer_a,
            self.refs["branch_b"],
            "lineage:shared-position",
        )
        position_collision = reconstruct_artifact_lineage(
            [position_second, position_first],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(position_collision["accepted_event_ids"], [])
        self.assertEqual(len(position_collision["transport_quarantine"]), 2)
        self.assertTrue(
            all(
                set(item["errors"]) == {"feed_position_collision"}
                for item in position_collision["transport_quarantine"]
            )
        )

    def test_actor_key_mismatch_and_private_extensions_fail_before_feed(self):
        with self.assertRaisesRegex(PeerSyncError, "actor key"):
            build_artifact_lineage_event(
                action=self.action("branch-a", self.signer_a, self.refs["branch_a"]),
                signer=self.signer_b,
                feed_id="lineage:origin-b",
            )
        with self.assertRaisesRegex(ContractError, "extensions"):
            self.action(
                "branch-private",
                self.signer_a,
                self.refs["branch_a"],
                extensions={
                    "x-private": {
                        "content": "must not publish",
                        "bytes_as_text": "must not publish",
                    }
                },
            )
        for feed_id in (LEARNER_ADDRESS_SENTENCES[0], "\ud800"):
            with self.subTest(feed_id=repr(feed_id)):
                with self.assertRaisesRegex(PeerSyncError, "opaque identifier"):
                    build_artifact_lineage_event(
                        action=self.action(
                            "invalid-feed-id", self.signer_a, self.refs["branch_a"]
                        ),
                        signer=self.signer_a,
                        feed_id=feed_id,
                    )

    def test_reconstruction_requires_exact_lineage_envelope_metadata(self):
        with self.assertRaisesRegex(PeerSyncError, "event ID"):
            build_artifact_lineage_event(
                action=self.action(
                    "builder-event-id", self.signer_a, self.refs["branch_a"]
                ),
                signer=self.signer_a,
                feed_id="lineage:origin-a",
                event_id="urn:hapa:language:event:artifact-lineage:caller-chosen",
            )
        cases = (
            ("aggregate_version", 2),
            ("extensions", {"x-test": True}),
            ("schema_version", "hapa.language.future"),
            ("signature_status", "signed"),
            ("actor_pseudonym", {"not": "a string"}),
            ("event_id", "urn:hapa:language:event:artifact-lineage:forged"),
            ("occurred_at", "2026-07-15T00:00:01Z"),
            ("unexpected_envelope_payload", {"signed": True}),
        )
        for field, value in cases:
            event = self.event(
                "bad-envelope-" + field,
                self.signer_a,
                self.refs["branch_a"],
                "lineage:origin-a",
            )
            event[field] = value
            self.resign_envelope(event, self.signer_a)
            result = reconstruct_artifact_lineage(
                [event],
                trust={self.signer_a.key_id: "trusted"},
                verifier=self.signer_a,
            )
            self.assertEqual(result["accepted_event_ids"], [])
            self.assertEqual(
                result["transport_quarantine"][0]["reason"],
                "invalid_lineage_event",
            )

    def test_lineage_optional_envelope_metadata_is_null_only_and_minimized(self):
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
            event = self.event(
                "metadata-%d" % index,
                self.signer_a,
                self.refs["branch_a"],
                "lineage:metadata-%d" % index,
            )
            event[field] = value
            self.resign_envelope(event, self.signer_a)
            result = reconstruct_artifact_lineage(
                [event],
                trust={self.signer_a.key_id: "trusted"},
                verifier=self.signer_a,
            )
            self.assertEqual(result["accepted_event_ids"], [])
            self.assertEqual(
                result["transport_quarantine"][0]["reason"],
                "invalid_lineage_event",
            )
            self.assertNotIn(value, canonical_json(result))

    def test_reconstruction_rejects_prose_card_ids_and_surrogates_without_echo(self):
        for index, sentence in enumerate(LEARNER_ADDRESS_SENTENCES):
            with self.subTest(kind="prose", index=index):
                event = self.event(
                    "private-card-%d" % index,
                    self.signer_a,
                    self.refs["branch_a"],
                    "lineage:private-card-%d" % index,
                )
                event["payload"]["action"]["card_id"] = sentence
                event["aggregate_id"] = sentence
                self.resign_lineage_payload(event, self.signer_a)
                result = reconstruct_artifact_lineage(
                    [event],
                    trust={self.signer_a.key_id: "trusted"},
                    verifier=self.signer_a,
                )
                self.assertEqual(result["accepted_event_ids"], [])
                self.assertEqual(
                    result["transport_quarantine"][0]["reason"],
                    "invalid_lineage_event",
                )
                self.assertNotIn(sentence, canonical_json(result))

        event = self.event(
            "surrogate-card",
            self.signer_a,
            self.refs["branch_a"],
            "lineage:surrogate-card",
        )
        event["payload"]["action"]["card_id"] = "\ud800"
        event["aggregate_id"] = "\ud800"
        result = reconstruct_artifact_lineage(
            [event],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertEqual(
            result["transport_quarantine"][0]["reason"],
            "invalid_lineage_event",
        )
        self.assertNotIn("\ud800", canonical_json(result))

    def test_python_rejects_noncanonical_signed_reference_order(self):
        action = create_lineage_action(
            action_id="urn:hapa:language:lineage-action:unsorted-wire",
            action="merge",
            strategy="explicit_synthesis",
            actor_ref={"actor_id": "actor:wire", "key_id": self.signer_a.key_id},
            card_id="C01",
            card_version="1.0.0",
            inputs=[self.refs["root"], self.refs["branch_a"]],
            result=self.refs["synthesis"],
            expected_heads=[self.refs["root"], self.refs["branch_a"]],
            occurred_at="2026-07-15T00:00:00Z",
        )
        event = build_artifact_lineage_event(
            action=action,
            signer=self.signer_a,
            feed_id="lineage:unsorted-wire",
        )
        event["payload"]["action"]["inputs"].reverse()
        event["payload"]["action"]["expected_heads"].reverse()
        self.resign_lineage_payload(event, self.signer_a)
        result = reconstruct_artifact_lineage(
            [event],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertEqual(
            result["transport_quarantine"][0]["reason"],
            "invalid_lineage_event",
        )

    def test_trust_is_exact_signing_key_and_feed_splice_is_denied(self):
        first = self.event("branch-a", self.signer_a, self.refs["branch_a"], "lineage:shared")
        second = build_artifact_lineage_event(
            action=self.action("branch-b", self.signer_b, self.refs["branch_b"]),
            signer=self.signer_b,
            feed_id="lineage:shared",
            feed_sequence=1,
            previous_digest=first["digest"],
        )
        result = reconstruct_artifact_lineage(
            [second, first],
            trust={self.signer_a.key_id: "trusted", self.signer_b.key_id: "trusted"},
            verifier={self.signer_a.key_id: self.signer_a, self.signer_b.key_id: self.signer_b},
            available_artifacts=[self.refs["root"]],
        )
        self.assertEqual(result["accepted_event_ids"], [first["event_id"]])
        self.assertEqual(result["transport_quarantine"][0]["reason"], "invalid_feed_chain")
        self.assertIn("feed_origin_key_splice", result["transport_quarantine"][0]["errors"])

    def test_runtime_plans_the_registered_lineage_feed_contract(self):
        event = self.event("branch-a", self.signer_a, self.refs["branch_a"], "lineage:origin-a")
        with tempfile.TemporaryDirectory() as state:
            runtime = PeerSyncRuntime(state, adapter=None)
            initialized = runtime.plan(
                "init", {"feed_id": "lineage:origin-a", "feed_type": "lineage"}
            )
            appended = runtime.plan(
                "append", {"feed_id": "lineage:origin-a", "event": event}
            )
        self.assertEqual(initialized["plan"]["feed_type"], "lineage")
        self.assertEqual(appended["plan"]["feed_type"], "lineage")

    def test_identical_invalid_event_replay_is_quarantine_idempotent(self):
        invalid = self.event(
            "branch-invalid-replay",
            self.signer_a,
            self.refs["branch_a"],
            "lineage:origin-a",
        )
        invalid["signature"] = "not-a-valid-signature"
        once = reconstruct_artifact_lineage(
            [invalid],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        replayed = reconstruct_artifact_lineage(
            [invalid, copy.deepcopy(invalid)],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(canonical_json(once), canonical_json(replayed))
        self.assertEqual(len(once["transport_quarantine"]), 1)

    def test_distinct_invalid_event_variants_have_distinct_minimized_fingerprints(self):
        valid = self.event(
            "branch-invalid-variants",
            self.signer_a,
            self.refs["branch_a"],
            "lineage:origin-a",
        )
        first = copy.deepcopy(valid)
        second = copy.deepcopy(valid)
        first["unexpected_envelope_payload"] = "variant-alpha-private-body"
        second["unexpected_envelope_payload"] = "variant-beta-private-body"
        result = reconstruct_artifact_lineage(
            [first, copy.deepcopy(first), second],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(len(result["transport_quarantine"]), 2)
        self.assertEqual(
            len(
                {
                    item["observed_input_fingerprint"]
                    for item in result["transport_quarantine"]
                }
            ),
            2,
        )
        serialized = canonical_json(result["transport_quarantine"])
        self.assertNotIn("variant-alpha-private-body", serialized)
        self.assertNotIn("variant-beta-private-body", serialized)

    def test_transport_fingerprint_hashes_original_bytes_before_classification(self):
        compact = b'{"event_id":"same"}'
        spaced = b'{ "event_id" : "same" }'
        result = reconstruct_artifact_lineage(
            [compact, spaced, copy.deepcopy(compact)],
            trust={},
            verifier=None,
        )
        self.assertEqual(len(result["transport_quarantine"]), 2)
        self.assertEqual(
            {
                item["observed_input_fingerprint"]
                for item in result["transport_quarantine"]
            },
            {sha256_hex(compact), sha256_hex(spaced)},
        )

    def test_non_json_event_is_quarantined_without_sort_boundary_crash(self):
        invalid = self.event(
            "branch-non-json",
            self.signer_a,
            self.refs["branch_a"],
            "lineage:origin-a",
        )
        invalid["extensions"] = {"x-test": float("nan")}
        result = reconstruct_artifact_lineage(
            [invalid],
            trust={self.signer_a.key_id: "trusted"},
            verifier=self.signer_a,
        )
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertEqual(
            result["transport_quarantine"][0]["reason"],
            "invalid_lineage_event",
        )


if __name__ == "__main__":
    unittest.main()
