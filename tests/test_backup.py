import base64
import hashlib
import hmac
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from hapa_language.backup import BackupError, BackupManager
from hapa_language.card_plane_outbox import CardPlaneOutbox
from hapa_language.events import create_event
from hapa_language.storage import Storage


class FixtureSigner:
    key_id = "fixture:key"

    def sign(self, message):
        return base64.b64encode(hmac.new(b"fixture", message, hashlib.sha256).digest()).decode()

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and hmac.compare_digest(signature, self.sign(message))


def private_event(number=1, previous=None):
    return create_event(
        event_type="learner.attempt.recorded",
        aggregate_id="attempt:%d" % number,
        aggregate_type="attempt",
        aggregate_version=number,
        feed_id="private:fixture",
        feed_sequence=number - 1,
        previous_digest=previous,
        actor_id="learner:local",
        payload={
            "projection": {
                "object_id": "attempt:%d" % number,
                "object_type": "attempt",
                "version": number,
                "operation": "upsert",
                "state": {"private": True},
            },
            "raw_transcript": "HAPA_PRIVATE_CANARY_BACKUP_%d" % number,
        },
        privacy_class="private_learner",
        export_class="private_backup",
        occurred_at="2026-07-14T00:00:0%d.000Z" % number,
    )


def public_event(signer):
    return create_event(
        event_type="card.created",
        aggregate_id="card:fixture",
        aggregate_type="card",
        aggregate_version=1,
        feed_id="public:fixture",
        feed_sequence=0,
        previous_digest=None,
        actor_id="curator:fixture",
        payload={
            "projection": {
                "object_id": "card:fixture",
                "object_type": "card",
                "version": 1,
                "operation": "upsert",
                "state": {"truth_state": "candidate"},
            }
        },
        privacy_class="public_knowledge",
        export_class="public_feed",
        occurred_at="2026-07-14T00:00:00.000Z",
        signer=signer,
    )


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "state"
        self.store = Storage(self.root)
        self.signer = FixtureSigner()
        self.first = private_event()
        self.assertTrue(self.store.append_event("private", self.first).accepted)
        self.assertTrue(
            self.store.append_event("public", public_event(self.signer), verifier=self.signer).accepted
        )
        self.manager = BackupManager(self.store, verifier=self.signer)

    def tearDown(self):
        self.temporary.cleanup()

    def test_backup_restores_both_ledgers_and_rebuilds_projections(self):
        backup = self.manager.create()
        verified = self.manager.verify(backup["path"])
        self.assertTrue(verified["ok"], verified["errors"])
        second = private_event(2, self.first["digest"])
        self.assertTrue(self.store.append_event("private", second).accepted)
        receipt = self.manager.restore(backup["path"])
        restored = Storage(self.root)
        self.assertEqual(len(restored.events("private")), 1)
        self.assertEqual(len(restored.events("public")), 1)
        self.assertTrue(Path(receipt["rollback_backup"]).is_dir())
        self.assertTrue(Path(receipt["audit_path"]).is_file())
        self.assertTrue(receipt["migration_audit"]["private"]["deterministic"])

    def test_tampered_or_missing_member_cannot_restore(self):
        backup = self.manager.create()
        private_path = Path(backup["path"]) / "private.sqlite3"
        with private_path.open("ab") as handle:
            handle.write(b"tamper")
        verified = self.manager.verify(backup["path"])
        self.assertFalse(verified["ok"])
        with self.assertRaises(BackupError):
            self.manager.restore(backup["path"])

        another = self.manager.create()
        (Path(another["path"]) / "public.sqlite3").unlink()
        self.assertFalse(self.manager.verify(another["path"])["ok"])

    def test_chain_tamper_is_detected_even_if_outer_digests_are_rewritten(self):
        backup = self.manager.create()
        bundle = Path(backup["path"])
        database = bundle / "private.sqlite3"
        connection = sqlite3.connect(str(database))
        try:
            connection.execute("DROP TRIGGER events_no_update")
            envelope = json.loads(connection.execute("SELECT envelope_json FROM events").fetchone()[0])
            envelope["payload"]["raw_transcript"] = "changed"
            connection.execute(
                "UPDATE events SET envelope_json = ? WHERE event_id = ?",
                (json.dumps(envelope), envelope["event_id"]),
            )
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            connection.close()
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(database) + suffix).unlink()
            except FileNotFoundError:
                pass
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        raw = database.read_bytes()
        manifest["databases"]["private"]["sha256"] = hashlib.sha256(raw).hexdigest()
        manifest["databases"]["private"]["byte_length"] = len(raw)
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode()
        manifest_path.write_bytes(manifest_bytes)
        (bundle / "manifest.sha256").write_text(hashlib.sha256(manifest_bytes).hexdigest() + "\n")
        verified = self.manager.verify(bundle)
        self.assertFalse(verified["ok"])
        self.assertTrue(any(error.get("error") == "database_chain_invalid" for error in verified["errors"]))

    def test_bundle_is_database_only_and_plaintext_truthful(self):
        (self.root / "bearer-token.txt").write_text("do-not-copy")
        backup = self.manager.create()
        bundle = Path(backup["path"])
        self.assertEqual(
            {path.name for path in bundle.iterdir()},
            {
                "private.sqlite3",
                "public.sqlite3",
                "card-plane.sqlite3",
                "manifest.json",
                "manifest.sha256",
            },
        )
        manifest_text = (bundle / "manifest.json").read_text().lower()
        self.assertIn("plaintext-owner-selected-copy", manifest_text)
        self.assertNotIn("do-not-copy", manifest_text)
        self.assertNotIn("encrypted", manifest_text)

    def test_manifest_shape_and_private_data_truth_fail_closed(self):
        malformed = self.manager.create()
        malformed_path = Path(malformed["path"])
        malformed_bytes = b"[]\n"
        (malformed_path / "manifest.json").write_bytes(malformed_bytes)
        (malformed_path / "manifest.sha256").write_text(
            hashlib.sha256(malformed_bytes).hexdigest() + "\n"
        )
        result = self.manager.verify(malformed_path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"], [{"error": "manifest_invalid"}])

        false_claim = self.manager.create()
        false_path = Path(false_claim["path"])
        manifest_path = false_path / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["contains_private_data"] = False
        encoded = (
            json.dumps(
                manifest,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
        manifest_path.write_bytes(encoded)
        (false_path / "manifest.sha256").write_text(
            hashlib.sha256(encoded).hexdigest() + "\n"
        )
        result = self.manager.verify(false_path)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                error.get("error") == "backup_private_data_flag_invalid"
                for error in result["errors"]
            )
        )

        duplicate = self.manager.create()
        duplicate_path = Path(duplicate["path"])
        manifest_path = duplicate_path / "manifest.json"
        encoded = manifest_path.read_text().replace(
            '"created_at":',
            '"created_at":"duplicate","created_at":',
            1,
        ).encode("utf-8")
        manifest_path.write_bytes(encoded)
        (duplicate_path / "manifest.sha256").write_text(
            hashlib.sha256(encoded).hexdigest() + "\n"
        )
        result = self.manager.verify(duplicate_path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["error"], "manifest_unreadable")

    def test_unexpected_bundle_members_are_rejected_without_echoing_names(self):
        backup = self.manager.create()
        bundle = Path(backup["path"])
        (bundle / "unexpected-private.txt").write_text("private canary")
        result = self.manager.verify(bundle)
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["errors"],
            [
                {
                    "error": "backup_members_inexact",
                    "missing_count": 0,
                    "unexpected_count": 1,
                }
            ],
        )
        self.assertNotIn("unexpected-private", json.dumps(result))

    def test_owner_selected_parent_permissions_are_not_changed(self):
        parent = Path(self.temporary.name) / "owner-selected"
        parent.mkdir(mode=0o755)
        os.chmod(str(parent), 0o755)
        before = stat.S_IMODE(parent.stat().st_mode)
        created = self.manager.create(parent / "bundle")
        self.assertTrue(Path(created["path"]).is_dir())
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), before)

        real = Path(self.temporary.name) / "real-destination"
        nested = real / "nested"
        nested.mkdir(parents=True)
        alias = Path(self.temporary.name) / "destination-alias"
        os.symlink(real, alias)
        through_alias = self.manager.create(alias / "nested" / "bundle")
        self.assertEqual(
            Path(through_alias["path"]),
            (nested / "bundle").resolve(),
        )

    def test_unsafe_live_card_plane_spool_cannot_publish_backup_or_restore_swap(self):
        CardPlaneOutbox(self.root, create=True)
        live = self.root / "card-plane" / "outbox.sqlite3"
        safe_backup = self.manager.create()
        published_before = sorted(
            path.name for path in (self.root / "backups").glob("backup-*")
        )
        database_inode = self.store.database_root.stat().st_ino
        before = (live.read_bytes(), live.stat().st_mode)
        os.chmod(live, 0o640)
        unsafe = (live.read_bytes(), live.stat().st_mode)

        with self.assertRaisesRegex(BackupError, "failed preflight"):
            self.manager.create()
        self.assertEqual(
            sorted(path.name for path in (self.root / "backups").glob("backup-*")),
            published_before,
        )
        self.assertEqual((live.read_bytes(), live.stat().st_mode), unsafe)

        with self.assertRaisesRegex(BackupError, "failed preflight"):
            self.manager.restore(safe_backup["path"])
        self.assertEqual(self.store.database_root.stat().st_ino, database_inode)
        self.assertEqual((live.read_bytes(), live.stat().st_mode), unsafe)
        self.assertNotEqual(before[1], unsafe[1])


if __name__ == "__main__":
    unittest.main()
