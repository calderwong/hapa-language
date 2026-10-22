import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.artifacts import (
    STREAM_CHUNK_BYTES,
    ArtifactError,
    ArtifactStore,
    ArtifactUnavailableError,
    _record_digest,
)
from hapa_language.events import canonical_json


def policy():
    return {
        "source": {"identifier": "fixture:microphone", "attribution": "test fixture"},
        "license": {"identifier": "fixture-private", "redistributable": False},
        "consent": {"required": True, "granted": True, "scope": ["local practice"]},
        "retention": {"policy": "local_until_deleted", "delete_after": None},
    }


def persist_availability(store, record, state, reason):
    value = json.loads(json.dumps(record))
    value["availability"]["state"] = state
    value["availability"]["reason"] = reason
    value["record_digest"] = _record_digest(value)
    store.metadata_path(value["digest"], value["artifact_class"]).write_text(
        canonical_json(value) + "\n", encoding="utf-8"
    )
    return value


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = ArtifactStore(self.temporary.name)

    def test_verified_descriptor_preserves_caller_and_candidate_truth(self):
        source = Path(self.temporary.name) / "verified-source"
        content = b"pinned descriptor bytes\n"
        source.write_bytes(content)
        descriptor = os.open(source, os.O_RDONLY)
        os.lseek(descriptor, 3, os.SEEK_SET)
        try:
            record = self.store.put_verified_descriptor(
                descriptor,
                hashlib.sha256(content).hexdigest(),
                len(content),
                media_type="text/plain",
                privacy_class="local_private",
                export_class="private_backup",
                **policy(),
                extensions={
                    "dataset_snapshot": {
                        "closure_status": "candidate_closure",
                        "snapshot_id": "fixture-snapshot",
                    }
                },
            )
            self.assertEqual(os.lseek(descriptor, 0, os.SEEK_CUR), 3)
            self.assertEqual(os.pread(descriptor, len(content), 0), content)
        finally:
            os.close(descriptor)
        self.assertEqual(record["digest"], hashlib.sha256(content).hexdigest())
        self.assertEqual(
            record["extensions"]["dataset_snapshot"]["closure_status"],
            "candidate_closure",
        )
        self.assertNotEqual(
            record["extensions"]["dataset_snapshot"]["closure_status"],
            "complete",
        )

    def test_open_verified_descriptor_is_borrowed_rewound_and_always_closed(self):
        content = b"stream this exact artifact\n"
        record = self.store.put_bytes(content, **policy())
        borrowed = -1
        with self.store.open_verified_descriptor(record["digest"]) as opened:
            borrowed, metadata = opened
            self.assertEqual(metadata["digest"], record["digest"])
            self.assertEqual(os.lseek(borrowed, 0, os.SEEK_CUR), 0)
            self.assertEqual(os.read(borrowed, 6), b"stream")
        with self.assertRaises(OSError):
            os.fstat(borrowed)

        borrowed = -1
        with self.assertRaisesRegex(RuntimeError, "caller failpoint"):
            with self.store.open_verified_descriptor(record["digest"]) as opened:
                borrowed = opened[0]
                raise RuntimeError("caller failpoint")
        with self.assertRaises(OSError):
            os.fstat(borrowed)

    def test_open_verified_descriptor_does_not_mistake_fd_zero_for_missing(self):
        content = b"fd zero remains a valid descriptor\n"
        record = self.store.put_bytes(content, **policy())
        try:
            saved_stdin = os.dup(0)
        except OSError:
            self.skipTest("stdin descriptor is unavailable")
        try:
            os.close(0)
            descriptor = os.open(self.store.content_path(record["digest"]), os.O_RDONLY)
            self.assertEqual(descriptor, 0)
            with mock.patch.object(
                self.store, "_open_content_descriptor", return_value=descriptor
            ):
                with self.store.open_verified_descriptor(record["digest"]) as opened:
                    self.assertEqual(opened[0], 0)
                    self.assertEqual(os.read(opened[0], len(content)), content)
            with self.assertRaises(OSError):
                os.fstat(0)
        finally:
            os.dup2(saved_stdin, 0)
            os.close(saved_stdin)

    def test_verified_descriptor_rejects_wrong_custody_without_publication(self):
        source = Path(self.temporary.name) / "wrong-custody"
        content = b"exact bytes"
        source.write_bytes(content)
        descriptor = os.open(source, os.O_RDONLY)
        try:
            with self.assertRaises(ArtifactError):
                self.store.put_verified_descriptor(
                    descriptor, "f" * 64, len(content), **policy()
                )
            with self.assertRaises(ArtifactError):
                self.store.put_verified_descriptor(
                    descriptor,
                    hashlib.sha256(content).hexdigest(),
                    len(content) + 1,
                    **policy(),
                )
        finally:
            os.close(descriptor)
        self.assertEqual(self.store.list_metadata(), [])
        self.assertFalse(
            self.store.content_path(hashlib.sha256(content).hexdigest()).exists()
        )

    def test_verified_descriptor_rejects_hardlink_fifo_and_mutation_race(self):
        source = Path(self.temporary.name) / "descriptor-source"
        content = b"mutation-race-original"
        source.write_bytes(content)
        hardlink = Path(self.temporary.name) / "descriptor-hardlink"
        os.link(source, hardlink)
        descriptor = os.open(source, os.O_RDONLY)
        try:
            with self.assertRaises(ArtifactError):
                self.store.put_verified_descriptor(
                    descriptor,
                    hashlib.sha256(content).hexdigest(),
                    len(content),
                    **policy(),
                )
        finally:
            os.close(descriptor)
        hardlink.unlink()

        fifo = Path(self.temporary.name) / "descriptor-fifo"
        os.mkfifo(fifo)
        fifo_descriptor = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            with self.assertRaises(ArtifactError):
                self.store.put_verified_descriptor(
                    fifo_descriptor, hashlib.sha256(b"").hexdigest(), 0, **policy()
                )
        finally:
            os.close(fifo_descriptor)

        original_stage = self.store._stage_stream

        def stage_then_mutate(stream, artifact_class):
            result = original_stage(stream, artifact_class)
            source.write_bytes(b"mutation-race-changed!")
            return result

        descriptor = os.open(source, os.O_RDONLY)
        try:
            with mock.patch.object(
                self.store, "_stage_stream", side_effect=stage_then_mutate
            ), self.assertRaises(ArtifactError):
                self.store.put_verified_descriptor(
                    descriptor,
                    hashlib.sha256(content).hexdigest(),
                    len(content),
                    **policy(),
                )
        finally:
            os.close(descriptor)
        self.assertEqual(self.store.list_metadata(), [])

    def tearDown(self):
        self.store.close()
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

    def test_unknown_digest_is_never_reported_available(self):
        digest = "f" * 64
        result = self.store.verify(digest)
        self.assertFalse(result["ok"])
        self.assertEqual(result["availability"], {
            "state": "missing",
            "reason": "resource_not_present",
        })
        self.assertEqual(result["errors"], ["metadata_missing", "content_missing"])
        described = self.store.describe(digest)
        self.assertEqual(described["availability"], result["availability"])
        with self.assertRaises(ArtifactUnavailableError):
            self.store.read_bytes(digest)

    def test_persisted_policy_preflight_prevents_reactivation_mutation(self):
        for state in ("withdrawn", "unavailable", "quarantined"):
            with self.subTest(state=state):
                content = ("blocked-" + state).encode("utf-8")
                digest = hashlib.sha256(content).hexdigest()
                record = self.store.register_missing(
                    digest,
                    expected_byte_length=len(content),
                    reason="not_acquired",
                    **policy()
                )
                persist_availability(self.store, record, state, state + "_by_policy")
                metadata_path = self.store.metadata_path(digest)
                before = metadata_path.read_bytes()
                self.assertFalse(self.store.content_path(digest).exists())

                with self.assertRaisesRegex(
                    ArtifactError, "forbids automatic reactivation from " + state
                ):
                    self.store.put_bytes(content, **policy())

                self.assertEqual(metadata_path.read_bytes(), before)
                self.assertFalse(self.store.content_path(digest).exists())
                self.assertEqual(
                    list((self.store.root / "raw" / "incoming").iterdir()), []
                )
                result = self.store.verify(digest)
                self.assertEqual(result["availability"]["state"], state)
                self.assertEqual(
                    result["availability"]["reason"], state + "_by_policy"
                )

        acquired = b"acquire-declared-missing"
        acquired_digest = hashlib.sha256(acquired).hexdigest()
        self.store.register_missing(
            acquired_digest,
            expected_byte_length=len(acquired),
            reason="catalog_declared_missing",
            **policy()
        )
        available = self.store.put_bytes(acquired, **policy())
        self.assertEqual(available["availability"]["state"], "available")
        self.assertEqual(self.store.read_bytes(acquired_digest), acquired)

        conflict = b"missing-policy-conflict"
        conflict_digest = hashlib.sha256(conflict).hexdigest()
        self.store.register_missing(
            conflict_digest,
            expected_byte_length=len(conflict),
            **policy()
        )
        changed_policy = policy()
        changed_policy["source"] = {"identifier": "fixture:other-source"}
        with self.assertRaisesRegex(ArtifactError, "conflicts"):
            self.store.put_bytes(conflict, **changed_policy)
        self.assertFalse(self.store.content_path(conflict_digest).exists())

        corrupt = b"corrupt-preflight"
        corrupt_digest = hashlib.sha256(corrupt).hexdigest()
        corrupt_record = self.store.register_missing(
            corrupt_digest,
            expected_byte_length=len(corrupt),
            **policy()
        )
        corrupt_path = self.store.metadata_path(corrupt_digest)
        corrupt_record["record_digest"] = "0" * 64
        corrupt_path.write_text(canonical_json(corrupt_record) + "\n", encoding="utf-8")
        corrupt_before = corrupt_path.read_bytes()
        with self.assertRaisesRegex(ArtifactError, "integrity verification"):
            self.store.put_bytes(corrupt, **policy())
        self.assertEqual(corrupt_path.read_bytes(), corrupt_before)
        self.assertFalse(self.store.content_path(corrupt_digest).exists())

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

    def test_streaming_limits_cleanup_and_file_ceiling_fail_closed(self):
        class GeneratedStream:
            def __init__(self, length):
                self.remaining = length
                self.requests = []

            def read(self, size):
                self.requests.append(size)
                if self.remaining == 0:
                    return b""
                length = min(size, self.remaining)
                self.remaining -= length
                return b"x" * length

        self.store.close()
        self.store = ArtifactStore(
            self.temporary.name,
            max_artifact_bytes=STREAM_CHUNK_BYTES * 65,
            max_artifact_files=1,
        )
        stream = GeneratedStream(STREAM_CHUNK_BYTES * 64 + 17)
        tracemalloc.start()
        try:
            baseline, _ = tracemalloc.get_traced_memory()
            first = self.store.put_stream(stream, **policy())
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(first["byte_length"], STREAM_CHUNK_BYTES * 64 + 17)
        self.assertLessEqual(max(stream.requests), STREAM_CHUNK_BYTES)
        self.assertLess(peak - baseline, STREAM_CHUNK_BYTES * 8)

        second_digest = hashlib.sha256(b"second").hexdigest()
        with self.assertRaisesRegex(ArtifactError, "file limit"):
            self.store.put_bytes(b"second", **policy())
        self.assertFalse(self.store.content_path(second_digest).exists())
        self.assertEqual(list((self.store.root / "raw" / "incoming").iterdir()), [])

        self.store.close()
        limited = ArtifactStore(
            Path(self.temporary.name) / "limited-state", max_artifact_bytes=8
        )
        try:
            with self.assertRaisesRegex(ArtifactError, "byte limit"):
                limited.put_stream(GeneratedStream(9), **policy())
            self.assertEqual(list((limited.root / "raw" / "incoming").iterdir()), [])
        finally:
            limited.close()

        metadata_limited = ArtifactStore(
            Path(self.temporary.name) / "metadata-limited-state",
            max_metadata_bytes=128,
        )
        metadata_digest = hashlib.sha256(b"metadata ceiling").hexdigest()
        try:
            with self.assertRaisesRegex(ArtifactError, "metadata exceeds"):
                metadata_limited.put_bytes(b"metadata ceiling", **policy())
            self.assertFalse(metadata_limited.content_path(metadata_digest).exists())
        finally:
            metadata_limited.close()

    def test_stable_idempotency_and_interrupted_publication_recovery(self):
        extension = {
            "dataset_snapshot": {
                "snapshot_id": "wikidict:pinned:fixture",
                "catalog_id": "wikidict:six-language:v1",
            }
        }
        first = self.store.put_bytes(b"restart-safe", extensions=extension, **policy())
        metadata_path = self.store.metadata_path(first["digest"])
        before = metadata_path.read_bytes()
        repeated = self.store.put_bytes(b"restart-safe", extensions=extension, **policy())
        self.assertEqual(repeated, first)
        self.assertEqual(metadata_path.read_bytes(), before)
        changed = policy()
        changed["source"] = {"identifier": "fixture:different"}
        with self.assertRaisesRegex(ArtifactError, "conflicts"):
            self.store.put_bytes(b"restart-safe", extensions=extension, **changed)
        with self.assertRaisesRegex(ArtifactError, "snapshot identifier"):
            self.store.put_bytes(
                b"invalid snapshot",
                extensions={"dataset_snapshot": {"catalog_id": "missing-id"}},
                **policy()
            )

        metadata_path.unlink()
        partial = self.store.verify(first["digest"])
        self.assertEqual(partial["availability"]["state"], "partial")
        self.assertEqual(partial["availability"]["reason"], "metadata_not_published")
        incoming = self.store.root / "raw" / "incoming" / ".incoming-crash-fixture"
        incoming.write_bytes(b"partial")
        metadata_incoming = metadata_path.parent / ".incoming-metadata-crash-fixture"
        metadata_incoming.write_bytes(b"partial metadata")
        self.store.close()
        self.store = ArtifactStore(self.temporary.name)
        self.assertFalse(incoming.exists())
        self.assertFalse(metadata_incoming.exists())
        recovered = self.store.put_bytes(b"restart-safe", extensions=extension, **policy())
        self.assertEqual(recovered["digest"], first["digest"])
        self.assertTrue(self.store.verify(first["digest"])["ok"])

    def test_managed_root_does_not_chmod_parent_and_partial_is_derived_only(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o755)
            before = stat.S_IMODE(os.stat(parent).st_mode)
            self.store = ArtifactStore(Path(parent) / "state")
            self.assertEqual(stat.S_IMODE(os.stat(parent).st_mode), before)
            with self.assertRaisesRegex(ArtifactError, "availability state"):
                self.store._build_record(
                    "a" * 64,
                    0,
                    artifact_class="raw",
                    media_type="application/octet-stream",
                    privacy_class="private_media",
                    export_class="never",
                    source=policy()["source"],
                    license_info=policy()["license"],
                    consent=policy()["consent"],
                    retention=policy()["retention"],
                    derivation=None,
                    availability_state="partial",
                    availability_reason="interrupted",
                    extensions=None,
                )
            self.store.close()
            self.store = ArtifactStore(self.temporary.name)

    def test_artifact_root_and_digest_prefix_symlinks_fail_closed(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as parent, tempfile.TemporaryDirectory() as outside:
            state_link = Path(parent) / "state-link"
            os.symlink(outside, state_link)
            with self.assertRaisesRegex(ArtifactError, "state root"):
                ArtifactStore(state_link)
        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as outside:
            os.symlink(outside, Path(state) / "artifacts")
            with self.assertRaisesRegex(ArtifactError, "real directory"):
                ArtifactStore(state)

        self.store = ArtifactStore(self.temporary.name)
        record = self.store.put_bytes(b"prefix", **policy())
        prefix = self.store.content_path(record["digest"]).parent
        content = self.store.content_path(record["digest"]).read_bytes()
        self.store.content_path(record["digest"]).unlink()
        prefix.rmdir()
        outside_prefix = Path(self.temporary.name) / "outside-prefix"
        outside_prefix.mkdir()
        (outside_prefix / record["digest"]).write_bytes(content)
        os.symlink(outside_prefix, prefix)
        result = self.store.verify(record["digest"])
        self.assertEqual(result["availability"]["state"], "quarantined")
        self.assertIn("content_path_unsafe", result["errors"])

    def test_close_is_idempotent_and_closed_store_fails_safely(self):
        self.store.close()
        self.store.close()
        self.assertEqual(self.store._root_descriptor, -1)
        self.assertEqual(self.store._state_descriptor, -1)
        with self.assertRaisesRegex(ArtifactError, "lock"):
            self.store.put_bytes(b"closed", **policy())
        with ArtifactStore(Path(self.temporary.name) / "context-state") as context_store:
            self.assertGreaterEqual(context_store._root_descriptor, 0)
        self.assertEqual(context_store._root_descriptor, -1)
        self.assertEqual(context_store._state_descriptor, -1)

    def test_repeated_failed_initialization_does_not_leak_descriptors(self):
        if not Path("/dev/fd").is_dir():
            self.skipTest("descriptor inventory unavailable")
        self.store.close()
        state = Path(self.temporary.name) / "failed-state"
        artifacts = state / "artifacts"
        outside = Path(self.temporary.name) / "failed-state-outside"
        artifacts.mkdir(parents=True)
        outside.mkdir()
        os.symlink(outside, artifacts / "raw")

        before = len(os.listdir("/dev/fd"))
        for _ in range(40):
            with self.assertRaisesRegex(ArtifactError, "real directory"):
                ArtifactStore(state)
        after = len(os.listdir("/dev/fd"))
        self.assertEqual(after, before)
        self.store = ArtifactStore(self.temporary.name)

    def test_fifo_entries_fail_without_blocking_startup_or_verify(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFO unavailable")
        self.store.close()
        incoming = (
            Path(self.temporary.name)
            / "artifacts"
            / "raw"
            / "incoming"
            / ".incoming-fifo"
        )
        os.mkfifo(incoming)
        root = str(Path(__file__).resolve().parents[1])
        startup_script = """
import sys
from hapa_language.artifacts import ArtifactError, ArtifactStore
try:
    ArtifactStore(sys.argv[1])
except ArtifactError:
    print("rejected")
    raise SystemExit(0)
raise SystemExit(2)
"""
        startup = subprocess.run(
            [sys.executable, "-c", startup_script, self.temporary.name],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=3,
            check=False,
        )
        self.assertEqual(startup.returncode, 0, startup.stderr)
        self.assertEqual(startup.stdout.strip(), "rejected")
        incoming.unlink()
        self.store = ArtifactStore(self.temporary.name)

        content = b"fifo-content"
        digest = hashlib.sha256(content).hexdigest()
        self.store.register_missing(
            digest, expected_byte_length=len(content), **policy()
        )
        content_path = self.store.content_path(digest)
        content_path.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(content_path)
        verify_script = """
import json, sys
from hapa_language.artifacts import ArtifactStore
store = ArtifactStore(sys.argv[1])
try:
    print(json.dumps(store.verify(sys.argv[2]), sort_keys=True))
finally:
    store.close()
"""
        verified = subprocess.run(
            [sys.executable, "-c", verify_script, self.temporary.name, digest],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=3,
            check=False,
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)
        result = json.loads(verified.stdout)
        self.assertEqual(result["availability"]["state"], "quarantined")
        self.assertIn("content_path_unsafe", result["errors"])
        content_path.unlink()

    def test_managed_hardlinks_fail_closed_without_mutating_external_target(self):
        self.store.close()
        lock_path = Path(self.temporary.name) / "artifacts" / ".vault.lock"
        lock_path.unlink()
        external_lock = Path(self.temporary.name) / "external-lock"
        external_lock.write_bytes(b"external-lock-sentinel")
        os.chmod(external_lock, 0o644)
        os.link(external_lock, lock_path)
        lock_mode = stat.S_IMODE(os.stat(external_lock).st_mode)
        lock_bytes = external_lock.read_bytes()
        with self.assertRaisesRegex(ArtifactError, "exactly one link"):
            ArtifactStore(self.temporary.name)
        self.assertEqual(stat.S_IMODE(os.stat(external_lock).st_mode), lock_mode)
        self.assertEqual(external_lock.read_bytes(), lock_bytes)
        lock_path.unlink()
        self.store = ArtifactStore(self.temporary.name)

        content = b"managed-content-hardlink"
        record = self.store.put_bytes(content, **policy())
        content_path = self.store.content_path(record["digest"])
        content_path.unlink()
        external_content = Path(self.temporary.name) / "external-content"
        external_content.write_bytes(content)
        os.chmod(external_content, 0o644)
        os.link(external_content, content_path)
        content_mode = stat.S_IMODE(os.stat(external_content).st_mode)
        content_bytes = external_content.read_bytes()
        result = self.store.verify(record["digest"])
        self.assertEqual(result["availability"]["state"], "quarantined")
        self.assertIn("content_path_unsafe", result["errors"])
        with self.assertRaisesRegex(ArtifactError, "exactly one link"):
            self.store.put_bytes(content, **policy())
        self.assertEqual(stat.S_IMODE(os.stat(external_content).st_mode), content_mode)
        self.assertEqual(external_content.read_bytes(), content_bytes)
        content_path.unlink()

        metadata_content = b"managed-metadata-hardlink"
        metadata_record = self.store.put_bytes(metadata_content, **policy())
        metadata_path = self.store.metadata_path(metadata_record["digest"])
        external_metadata = Path(self.temporary.name) / "external-metadata"
        external_metadata.write_bytes(metadata_path.read_bytes())
        os.chmod(external_metadata, 0o644)
        metadata_path.unlink()
        os.link(external_metadata, metadata_path)
        metadata_mode = stat.S_IMODE(os.stat(external_metadata).st_mode)
        metadata_bytes = external_metadata.read_bytes()
        result = self.store.verify(metadata_record["digest"])
        self.assertEqual(result["availability"]["state"], "quarantined")
        self.assertIn("metadata_invalid", result["errors"])
        with self.assertRaisesRegex(ArtifactError, "exactly one link"):
            self.store.put_bytes(metadata_content, **policy())
        self.assertEqual(stat.S_IMODE(os.stat(external_metadata).st_mode), metadata_mode)
        self.assertEqual(external_metadata.read_bytes(), metadata_bytes)
        metadata_path.unlink()


if __name__ == "__main__":
    unittest.main()
