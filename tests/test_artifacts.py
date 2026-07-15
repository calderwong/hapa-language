import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from hapa_language.artifacts import ArtifactError, ArtifactStore, ArtifactUnavailableError


def policy():
    return {
        "source": {"identifier": "fixture:microphone", "attribution": "test fixture"},
        "license": {"identifier": "fixture-private", "redistributable": False},
        "consent": {"required": True, "granted": True, "scope": ["local practice"]},
        "retention": {"policy": "local_until_deleted", "delete_after": None},
    }


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = ArtifactStore(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_content_address_raw_and_derived_are_separate(self):
        raw = self.store.put_bytes(b"fixture audio", media_type="audio/wav", **policy())
        self.assertEqual(raw["digest"], hashlib.sha256(b"fixture audio").hexdigest())
        self.assertEqual(self.store.read_bytes(raw["digest"]), b"fixture audio")
        derived = self.store.put_bytes(
            b"fixture audio",
            artifact_class="derived",
            media_type="application/json",
            derivation={"type": "transcript", "parent_artifact_ids": [raw["artifact_id"]]},
            **policy()
        )
        self.assertEqual(raw["digest"], derived["digest"])
        self.assertNotEqual(raw["artifact_id"], derived["artifact_id"])
        self.assertNotEqual(
            self.store.content_path(raw["digest"], "raw"),
            self.store.content_path(derived["digest"], "derived"),
        )

    def test_tampered_bytes_and_metadata_are_not_served(self):
        record = self.store.put_bytes(b"trusted", **policy())
        self.store.content_path(record["digest"]).write_bytes(b"tampered")
        result = self.store.verify(record["digest"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["availability"]["state"], "quarantined")
        with self.assertRaises(ArtifactError):
            self.store.read_bytes(record["digest"])

        other = self.store.put_bytes(b"metadata", **policy())
        metadata_path = self.store.metadata_path(other["digest"])
        metadata = json.loads(metadata_path.read_text())
        metadata["source"]["identifier"] = "attacker"
        metadata_path.write_text(json.dumps(metadata))
        self.assertIn("metadata_digest_mismatch", self.store.verify(other["digest"])["errors"])

    def test_missing_resource_has_explicit_truth_state(self):
        digest = "a" * 64
        missing = self.store.register_missing(digest, reason="peer_did_not_supply_media", **policy())
        self.assertEqual(missing["availability"]["state"], "missing")
        self.assertEqual(self.store.describe(digest)["availability"]["state"], "missing")
        with self.assertRaises(ArtifactUnavailableError):
            self.store.read_bytes(digest)

    def test_public_rights_and_private_export_policy_fail_closed(self):
        values = policy()
        with self.assertRaisesRegex(ArtifactError, "redistribution"):
            self.store.put_bytes(
                b"public",
                privacy_class="public_knowledge",
                export_class="public_feed",
                **values
            )
        values["license"] = {"identifier": "CC-BY-4.0", "redistributable": True}
        values["consent"] = {"required": True, "granted": False}
        with self.assertRaisesRegex(ArtifactError, "consent"):
            self.store.put_bytes(
                b"public",
                privacy_class="public_knowledge",
                export_class="public_feed",
                **values
            )
        with self.assertRaisesRegex(ArtifactError, "private artifact"):
            self.store.put_bytes(b"private", export_class="public_feed", **policy())

    def test_symlink_is_not_followed(self):
        record = self.store.put_bytes(b"safe", **policy())
        path = self.store.content_path(record["digest"])
        target = Path(self.temporary.name) / "outside"
        target.write_bytes(b"safe")
        path.unlink()
        try:
            os.symlink(str(target), str(path))
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links unavailable")
        result = self.store.verify(record["digest"])
        self.assertFalse(result["ok"])
        self.assertIn("content_path_symlink", result["errors"])


if __name__ == "__main__":
    unittest.main()
