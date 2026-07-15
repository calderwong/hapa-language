import base64
import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hapa_language.events import create_event
from hapa_language.storage import Storage, StorageError, scan_public_payload


class FixtureSigner:
    key_id = "fixture:key"

    def sign(self, message):
        return base64.b64encode(hmac.new(b"fixture", message, hashlib.sha256).digest()).decode()

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and hmac.compare_digest(signature, self.sign(message))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = Storage(Path(self.temporary.name))
        self.signer = FixtureSigner()

    def tearDown(self):
        self.temporary.cleanup()

    def private_event(self, **changes):
        values = dict(
            event_type="learner.attempt.recorded",
            aggregate_id="attempt:1",
            aggregate_type="attempt",
            aggregate_version=1,
            feed_id="learner-feed:1",
            feed_sequence=0,
            previous_digest=None,
            actor_id="learner:local",
            payload={
                "projection": {
                    "object_id": "attempt:1",
                    "object_type": "attempt",
                    "version": 1,
                    "operation": "upsert",
                    "state": {"recognized": True},
                },
                "raw_transcript": "private words",
            },
            privacy_class="private_learner",
            export_class="never",
            occurred_at="2026-07-14T00:00:00.000Z",
        )
        values.update(changes)
        return create_event(**values)

    def public_event(self, **changes):
        values = dict(
            event_type="card.created",
            aggregate_id="card:1",
            aggregate_type="card",
            aggregate_version=1,
            feed_id="public-feed:1",
            feed_sequence=0,
            previous_digest=None,
            actor_id="curator:1",
            payload={
                "projection": {
                    "object_id": "card:1",
                    "object_type": "card",
                    "version": 1,
                    "operation": "upsert",
                    "state": {"truth_state": "candidate"},
                }
            },
            privacy_class="public_knowledge",
            export_class="public_feed",
            occurred_at="2026-07-14T00:00:00.000Z",
            signer=self.signer,
        )
        values.update(changes)
        return create_event(**values)

    def test_files_are_partitioned_and_sqlite_controls_are_enabled(self):
        self.assertNotEqual(self.store.path("private"), self.store.path("public"))
        for partition in ("private", "public"):
            connection = self.store.connect(partition)
            try:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            finally:
                connection.close()

    def test_append_is_immutable_idempotent_and_rebuildable(self):
        event = self.private_event()
        first = self.store.append_event("private", event)
        again = self.store.append_event("private", event)
        self.assertTrue(first.accepted)
        self.assertTrue(again.idempotent)
        before = self.store.projection_digest("private")
        rebuilt = self.store.rebuild_projections("private")
        self.assertEqual(before, rebuilt.projection_digest)
        self.assertEqual(self.store.projection("private", "attempt:1")["state"]["recognized"], True)
        connection = self.store.connect("private")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE events SET actor_id = 'attacker'")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM events")
        finally:
            connection.close()

    def test_partition_violation_and_duplicate_digest_conflict_are_quarantined(self):
        private = self.private_event()
        wrong = self.store.append_event("public", private, verifier=self.signer)
        self.assertTrue(wrong.quarantined)
        self.assertIn("private_event_in_public_partition", wrong.reason)
        self.store.append_event("private", private)
        altered = dict(private)
        altered["digest"] = "f" * 64
        conflict = self.store.append_event("private", altered)
        self.assertTrue(conflict.quarantined)
        self.assertGreaterEqual(len(self.store.quarantine("private")), 1)

    def test_public_signature_privacy_scan_outbox_and_ack_truth(self):
        event = self.public_event()
        accepted = self.store.append_event("public", event, verifier=self.signer)
        self.assertTrue(accepted.accepted, accepted.reason)
        intent = self.store.queue_publication(
            event["event_id"], audience="selected peers", license_id="CC-BY-4.0", identity_mode="attributed"
        )
        self.assertEqual(intent["state"], "local-unacknowledged")
        self.assertEqual(self.store.export_public_events(), [])
        receipt = {
            "event_id": event["event_id"],
            "digest": event["digest"],
            "feed_key": "a" * 64,
            "block_index": 1,
            "feed_length": 2,
        }
        acknowledged = self.store.acknowledge_publication(event["event_id"], receipt)
        self.assertEqual(acknowledged["state"], "acknowledged")
        self.assertEqual(len(self.store.export_public_events()), 1)

        leaked = self.public_event(
            event_id="urn:hapa:language:event:leak",
            payload={"raw_transcript": "HAPA_PRIVATE_CANARY_DO_NOT_EXPORT"},
        )
        denied = self.store.append_event("public", leaked, verifier=self.signer)
        self.assertTrue(denied.quarantined)
        self.assertIn("prohibited_private_field", denied.reason)

    def test_public_payload_scanner_is_specific(self):
        self.assertEqual(scan_public_payload({"mastery_dimensions": ["recognition"]}), ())
        self.assertTrue(scan_public_payload({"learner_profile": {"name": "x"}}))


if __name__ == "__main__":
    unittest.main()

