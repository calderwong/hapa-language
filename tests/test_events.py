import base64
import hashlib
import hmac
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import (
    EventError,
    IdentitySidecar,
    canonical_json,
    create_event,
    event_digest,
    validate_event,
)


class HmacSigner:
    key_id = "fixture:hmac-key"

    def __init__(self):
        self.key = b"fixture-only-signing-key"

    def sign(self, message):
        return base64.b64encode(hmac.new(self.key, message, hashlib.sha256).digest()).decode()

    def verify(self, message, signature, *, key_id=None):
        expected = self.sign(message)
        return key_id == self.key_id and hmac.compare_digest(signature, expected)


class EventTests(unittest.TestCase):
    def setUp(self):
        self.signer = HmacSigner()

    def public_event(self):
        return create_event(
            event_type="card.created",
            aggregate_id="urn:hapa:card:test",
            aggregate_type="card",
            aggregate_version=1,
            feed_id="urn:hapa:feed:test",
            feed_sequence=0,
            previous_digest=None,
            actor_id="urn:hapa:actor:test",
            payload={"title": "間", "values": [2, 1]},
            privacy_class="public_knowledge",
            export_class="public_feed",
            occurred_at="2026-07-14T00:00:00.000Z",
            signer=self.signer,
        )

    def test_canonical_json_and_signed_envelope_are_deterministic(self):
        self.assertEqual(canonical_json({"b": 1, "a": "間"}), '{"a":"間","b":1}')
        event = self.public_event()
        self.assertEqual(event["digest"], event_digest(event))
        result = validate_event(event, verifier=self.signer)
        self.assertTrue(result.ok, result.errors)

    def test_tamper_and_wrong_chain_are_rejected(self):
        event = self.public_event()
        event["payload"]["title"] = "tampered"
        result = validate_event(event, verifier=self.signer)
        self.assertIn("payload_digest_mismatch", result.errors)
        self.assertIn("event_digest_mismatch", result.errors)
        chain = validate_event(
            self.public_event(), expected_sequence=1, expected_previous_digest="bad", verifier=self.signer
        )
        self.assertIn("unexpected_feed_sequence", chain.errors)
        self.assertIn("previous_digest_mismatch", chain.errors)

    def test_public_fails_closed_without_signer_private_stays_local(self):
        arguments = dict(
            event_type="attempt.recorded",
            aggregate_id="attempt:1",
            aggregate_type="attempt",
            aggregate_version=1,
            feed_id="private:learner:1",
            feed_sequence=0,
            previous_digest=None,
            actor_id="learner:local",
            payload={"score": 1},
            occurred_at="2026-07-14T00:00:00.000Z",
        )
        with self.assertRaises(EventError):
            create_event(
                **arguments, privacy_class="public_knowledge", export_class="public_feed"
            )
        private = create_event(
            **arguments, privacy_class="private_learner", export_class="never"
        )
        self.assertEqual(private["signature_status"], "unsigned_local")
        self.assertTrue(validate_event(private).ok)

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_node_identity_persists_and_signs_without_exposing_private_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            sidecar = IdentitySidecar(Path(temporary))
            first = sidecar.identity()
            signature = sidecar.sign(b"meaning-card")
            self.assertTrue(sidecar.verify(b"meaning-card", signature, key_id=first["key_id"]))
            self.assertFalse(sidecar.verify(b"changed", signature, key_id=first["key_id"]))
            second = IdentitySidecar(Path(temporary)).identity()
            self.assertEqual(first, second)
            identity_root = Path(temporary) / "identity"
            for name in ("ed25519-private.pem", "ed25519-public.pem"):
                self.assertEqual(os.stat(identity_root / name).st_mode & 0o777, 0o600)
            self.assertNotIn("private", canonical_json(first).casefold())


if __name__ == "__main__":
    unittest.main()

