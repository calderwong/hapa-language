import hashlib
import itertools
import os
import sqlite3
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from hapa_language.events import canonical_json, sha256_hex
from hapa_language.peer_snapshots import (
    APPLICATION_ID,
    COMMAND_SCHEMA,
    SNAPSHOT_SCHEMA,
    STORAGE_SCHEMA_VERSION,
    PeerSnapshotConflict,
    PeerSnapshotError,
    PeerSnapshotStore,
    snapshot_analysis,
    snapshot_digest,
    validate_snapshot,
)


def _body(name, value=None):
    return {"artifact_id": name, "value": value if value is not None else name}


def _object(name, *, kind="card_bundle", value=None):
    body = _body(name, value)
    return {"kind": kind, "digest": sha256_hex(canonical_json(body)), "body": body}


def _snapshot(
    version=1,
    *,
    replica_id="replica:alpha",
    source_peer_id="peer:one",
    objects=None,
    heads=None,
    ancestry=None,
    media=None,
    verification_status="verified",
):
    supplied = list(objects or [_object("card:%d" % version)])
    return {
        "schema_version": SNAPSHOT_SCHEMA,
        "replica_id": replica_id,
        "replica_version": version,
        "source_peer_id": source_peer_id,
        "objects": supplied,
        "heads": list(heads if heads is not None else [supplied[-1]["digest"]]),
        "ancestry": list(ancestry or []),
        "media": list(media or []),
        "custody": {
            "transport": "hypercore",
            "feed_key": "feed-key-%s" % source_peer_id,
            "feed_length": version,
            "receipt_digests": [sha256_hex("receipt:%d" % version)],
            "verification_status": verification_status,
        },
    }


def _outside_fingerprint(root):
    root = Path(root)
    rows = []
    for path in sorted(root.rglob("*"), key=lambda value: str(value.relative_to(root))):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] == "peer-snapshots":
            continue
        details = path.lstat()
        if stat.S_ISREG(details.st_mode):
            content = path.read_bytes()
        elif stat.S_ISLNK(details.st_mode):
            content = os.readlink(path).encode("utf-8")
        else:
            content = b""
        rows.append(
            (
                str(relative),
                stat.S_IFMT(details.st_mode),
                stat.S_IMODE(details.st_mode),
                hashlib.sha256(content).hexdigest(),
            )
        )
    return tuple(rows)


def _peer_tree(root):
    peer = Path(root) / "peer-snapshots"
    if not peer.exists():
        return {}
    result = {}
    for path in sorted(peer.rglob("*"), key=lambda value: str(value.relative_to(peer))):
        details = path.lstat()
        key = str(path.relative_to(peer))
        if stat.S_ISREG(details.st_mode):
            result[key] = ("file", path.read_bytes(), stat.S_IMODE(details.st_mode))
        elif stat.S_ISLNK(details.st_mode):
            result[key] = ("symlink", os.readlink(path), stat.S_IMODE(details.st_mode))
        else:
            result[key] = ("directory", b"", stat.S_IMODE(details.st_mode))
    return result


class PeerSnapshotContractTests(unittest.TestCase):
    def test_v1_snapshot_is_closed_normalized_and_permutation_invariant(self):
        first = _object("a")
        second = _object("b", kind="registry_entry")
        receipt_one = sha256_hex("receipt-one")
        receipt_two = sha256_hex("receipt-two")
        snapshot = _snapshot(
            objects=[second, first],
            heads=[second["digest"], first["digest"]],
            ancestry=[
                {"child_digest": second["digest"], "parent_digest": first["digest"]}
            ],
        )
        snapshot["custody"]["receipt_digests"] = [receipt_two, receipt_one]
        reversed_snapshot = dict(snapshot)
        reversed_snapshot["objects"] = list(reversed(snapshot["objects"]))
        reversed_snapshot["heads"] = list(reversed(snapshot["heads"]))
        reversed_snapshot["custody"] = dict(snapshot["custody"])
        reversed_snapshot["custody"]["receipt_digests"] = list(
            reversed(snapshot["custody"]["receipt_digests"])
        )

        self.assertEqual(snapshot_digest(snapshot), snapshot_digest(reversed_snapshot))
        normalized = validate_snapshot(snapshot)
        self.assertEqual(
            normalized["heads"], sorted([first["digest"], second["digest"]])
        )
        self.assertEqual(
            normalized["custody"]["receipt_digests"],
            sorted([receipt_one, receipt_two]),
        )

        for mutation, code in (
            ({**snapshot, "created_at": "2026-01-01T00:00:00Z"}, "contract_fields"),
            ({**snapshot, "schema_version": "hapa.language.peer-snapshot.v2"}, "snapshot_schema"),
        ):
            with self.subTest(code=code), self.assertRaises(PeerSnapshotError) as caught:
                validate_snapshot(mutation)
            self.assertEqual(caught.exception.code, code)

        local = _snapshot(objects=[_object("local")])
        local["objects"][0]["body"]["local_path"] = "/private/cache/card.json"
        local["objects"][0]["digest"] = sha256_hex(
            canonical_json(local["objects"][0]["body"])
        )
        with self.assertRaises(PeerSnapshotError) as caught:
            validate_snapshot(local)
        self.assertEqual(caught.exception.code, "local_metadata_forbidden")

    def test_analysis_exposes_gaps_missing_media_and_competing_heads(self):
        left = _object("left")
        right = _object("right")
        absent_parent = sha256_hex("absent-parent")
        missing_media = sha256_hex("missing-media")
        snapshot = _snapshot(
            objects=[right, left],
            heads=[right["digest"], left["digest"]],
            ancestry=[
                {"child_digest": left["digest"], "parent_digest": absent_parent}
            ],
            media=[
                {
                    "content_digest": missing_media,
                    "required": True,
                    "availability": "missing",
                }
            ],
        )
        analysis = snapshot_analysis(snapshot)
        self.assertEqual(analysis["status"], "partial")
        self.assertEqual(analysis["gap_digests"], [absent_parent])
        self.assertEqual(analysis["missing_media_digests"], [missing_media])
        self.assertTrue(analysis["competing_heads"])
        self.assertEqual(analysis, snapshot_analysis(validate_snapshot(snapshot)))

    def test_cycles_bad_digests_and_unknown_command_fields_fail_closed(self):
        left = _object("left")
        right = _object("right")
        snapshot = _snapshot(
            objects=[left, right],
            ancestry=[
                {"child_digest": left["digest"], "parent_digest": right["digest"]},
                {"child_digest": right["digest"], "parent_digest": left["digest"]},
            ],
        )
        with self.assertRaises(PeerSnapshotError) as caught:
            validate_snapshot(snapshot)
        self.assertEqual(caught.exception.code, "ancestry_cycle")

        bad = _snapshot()
        bad["objects"][0]["digest"] = "0" * 64
        with self.assertRaises(PeerSnapshotError) as caught:
            validate_snapshot(bad)
        self.assertEqual(caught.exception.code, "object_digest_mismatch")

        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            receipt = store.store_snapshot(
                _snapshot(), idempotency_key="store-one", expected_replica_version=0
            )
            command = {
                "schema_version": COMMAND_SCHEMA,
                "operation": "verify",
                "idempotency_key": "verify-one",
                "replica_id": "replica:alpha",
                "expected_replica_version": 1,
                "snapshot_digest": receipt["snapshot_digest"],
                "local_path": "/tmp/escape",
            }
            with self.assertRaises(PeerSnapshotError) as caught:
                store.apply_command(command)
            self.assertEqual(caught.exception.code, "contract_fields")


class PeerSnapshotStoreTests(unittest.TestCase):
    def _root_with_external_state(self, temporary):
        root = Path(temporary)
        (root / "database").mkdir()
        (root / "database" / "private.sqlite3").write_bytes(b"external-ledger")
        (root / "recommendations.json").write_text(
            canonical_json({"seed": "must-not-change"}), encoding="utf-8"
        )
        return root

    def test_store_replay_restart_and_all_workflow_operations_are_isolated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = self._root_with_external_state(temporary)
            outside = _outside_fingerprint(root)
            store = PeerSnapshotStore(root)
            self.assertEqual(_outside_fingerprint(root), outside)

            first = store.store_snapshot(
                _snapshot(1), idempotency_key="store-1", expected_replica_version=0
            )
            self.assertEqual(_outside_fingerprint(root), outside)
            replay = store.store_snapshot(
                _snapshot(1), idempotency_key="store-1", expected_replica_version=0
            )
            self.assertTrue(replay["idempotent"])
            self.assertEqual(replay["snapshot_digest"], first["snapshot_digest"])
            self.assertEqual(_outside_fingerprint(root), outside)

            verified = store.verify(
                "replica:alpha",
                first["snapshot_digest"],
                expected_replica_version=1,
                idempotency_key="verify-1",
            )
            self.assertEqual(_outside_fingerprint(root), outside)
            store.materialize(
                "replica:alpha",
                first["snapshot_digest"],
                expected_replica_version=1,
                idempotency_key="materialize-1",
            )
            self.assertEqual(_outside_fingerprint(root), outside)
            retried = store.retry(
                "replica:alpha",
                verified["operation_id"],
                expected_replica_version=1,
                idempotency_key="retry-1",
            )
            self.assertEqual(retried["prior_operation_id"], verified["operation_id"])
            self.assertEqual(_outside_fingerprint(root), outside)

            second = store.store_snapshot(
                _snapshot(2), idempotency_key="store-2", expected_replica_version=1
            )
            self.assertEqual(_outside_fingerprint(root), outside)
            store.rebase(
                "replica:alpha",
                first["snapshot_digest"],
                second["snapshot_digest"],
                expected_replica_version=2,
                idempotency_key="rebase-1",
            )
            self.assertEqual(_outside_fingerprint(root), outside)
            object_bytes = {
                path.relative_to(store.objects_root): path.read_bytes()
                for path in store.objects_root.rglob("*.json")
            }
            store.discard(
                "replica:alpha",
                first["snapshot_digest"],
                expected_replica_version=2,
                idempotency_key="discard-1",
            )
            self.assertEqual(
                object_bytes,
                {
                    path.relative_to(store.objects_root): path.read_bytes()
                    for path in store.objects_root.rglob("*.json")
                },
            )
            self.assertEqual(_outside_fingerprint(root), outside)

            reopened = PeerSnapshotStore(root)
            self.assertEqual(reopened.replicas()[0]["replica_version"], 2)
            self.assertEqual(
                reopened.get_snapshot(second["snapshot_digest"])["snapshot"],
                validate_snapshot(_snapshot(2)),
            )
            self.assertEqual(_outside_fingerprint(root), outside)

    def test_changed_idempotency_payload_and_stale_cas_do_not_advance_replica(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            first = store.store_snapshot(
                _snapshot(1), idempotency_key="same-key", expected_replica_version=0
            )
            changed = _snapshot(1, source_peer_id="peer:changed")
            with self.assertRaises(PeerSnapshotConflict) as caught:
                store.store_snapshot(
                    changed, idempotency_key="same-key", expected_replica_version=0
                )
            self.assertEqual(caught.exception.code, "idempotency_conflict")
            with self.assertRaises(PeerSnapshotConflict) as caught:
                store.store_snapshot(
                    _snapshot(1, source_peer_id="peer:stale"),
                    idempotency_key="stale-key",
                    expected_replica_version=0,
                )
            self.assertEqual(caught.exception.code, "replica_version_conflict")
            self.assertEqual(
                store.replicas(),
                [
                    {
                        "replica_id": "replica:alpha",
                        "replica_version": 1,
                        "snapshot_digest": first["snapshot_digest"],
                    }
                ],
            )
            self.assertEqual(len(store.list_snapshots(include_discarded=True)), 1)

    def test_local_verification_refuses_unready_or_unverified_custody_without_state_change(self):
        object_one = _object("one")
        object_two = _object("two")
        absent_parent = sha256_hex("absent-parent")
        missing_media = sha256_hex("missing-media")
        cases = (
            (
                "unverified-custody",
                _snapshot(verification_status="unverified"),
                "unverified",
            ),
            (
                "quarantined-custody",
                _snapshot(verification_status="quarantined"),
                "quarantined",
            ),
            (
                "ancestry-gap",
                _snapshot(
                    objects=[object_one],
                    ancestry=[
                        {
                            "child_digest": object_one["digest"],
                            "parent_digest": absent_parent,
                        }
                    ],
                ),
                "partial",
            ),
            (
                "missing-media",
                _snapshot(
                    objects=[object_one],
                    media=[
                        {
                            "content_digest": missing_media,
                            "required": True,
                            "availability": "missing",
                        }
                    ],
                ),
                "partial",
            ),
            (
                "competing-heads",
                _snapshot(
                    objects=[object_one, object_two],
                    heads=[object_one["digest"], object_two["digest"]],
                ),
                "conflict",
            ),
        )
        for name, snapshot, expected_status in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                store = PeerSnapshotStore(temporary)
                receipt = store.store_snapshot(
                    snapshot,
                    idempotency_key="store-" + name,
                    expected_replica_version=0,
                )
                self.assertEqual(receipt["analysis"]["status"], expected_status)
                before = store.get_snapshot(receipt["snapshot_digest"])["state"]
                with self.assertRaises(PeerSnapshotConflict) as caught:
                    store.verify(
                        "replica:alpha",
                        receipt["snapshot_digest"],
                        expected_replica_version=1,
                        idempotency_key="verify-" + name,
                    )
                self.assertEqual(caught.exception.code, "snapshot_not_verifiable")
                after = store.get_snapshot(receipt["snapshot_digest"])["state"]
                self.assertEqual(after, before)
                self.assertFalse(after["verified"])
                self.assertFalse(after["materialized"])

    def test_materialize_requires_prior_local_verification_and_never_auto_verifies(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            receipt = store.store_snapshot(
                _snapshot(),
                idempotency_key="store-ready",
                expected_replica_version=0,
            )
            digest = receipt["snapshot_digest"]
            before = store.get_snapshot(digest)["state"]
            with self.assertRaises(PeerSnapshotConflict) as caught:
                store.materialize(
                    "replica:alpha",
                    digest,
                    expected_replica_version=1,
                    idempotency_key="materialize-too-early",
                )
            self.assertEqual(caught.exception.code, "snapshot_not_verified")
            self.assertEqual(store.get_snapshot(digest)["state"], before)

            store.verify(
                "replica:alpha",
                digest,
                expected_replica_version=1,
                idempotency_key="verify-ready",
            )
            verified = store.get_snapshot(digest)["state"]
            self.assertTrue(verified["verified"])
            self.assertFalse(verified["materialized"])
            store.materialize(
                "replica:alpha",
                digest,
                expected_replica_version=1,
                idempotency_key="materialize-after-verify",
            )
            materialized = store.get_snapshot(digest)["state"]
            self.assertTrue(materialized["verified"])
            self.assertTrue(materialized["materialized"])

    def test_concurrent_replica_cas_has_exactly_one_winner(self):
        with tempfile.TemporaryDirectory() as temporary:
            first_store = PeerSnapshotStore(temporary)
            second_store = PeerSnapshotStore(temporary)
            barrier = threading.Barrier(2)

            def contend(store, peer, key):
                barrier.wait(timeout=5)
                try:
                    return (
                        "won",
                        store.store_snapshot(
                            _snapshot(1, source_peer_id=peer),
                            idempotency_key=key,
                            expected_replica_version=0,
                        ),
                    )
                except PeerSnapshotConflict as exc:
                    return (exc.code, None)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(
                    pool.map(
                        lambda arguments: contend(*arguments),
                        (
                            (first_store, "peer:left", "left"),
                            (second_store, "peer:right", "right"),
                        ),
                    )
                )
            self.assertEqual(sorted(result[0] for result in results), [
                "replica_version_conflict",
                "won",
            ])
            reopened = PeerSnapshotStore(temporary)
            self.assertEqual(len(reopened.list_snapshots(include_discarded=True)), 1)
            self.assertEqual(reopened.replicas()[0]["replica_version"], 1)

    def test_quarantine_is_minimized_cardinality_idempotent_and_isolated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = self._root_with_external_state(temporary)
            outside = _outside_fingerprint(root)
            store = PeerSnapshotStore(root)
            canary = "HAPA_PRIVATE_CANARY_peer-cache-must-not-store-this"
            first = store.quarantine(
                {"raw_attempt": canary},
                reason="signature_invalid",
                errors=("bad_signature", "bad_signature"),
            )
            second = store.quarantine(
                {"raw_attempt": canary},
                reason="signature_invalid",
                errors=("bad_signature",),
            )
            self.assertFalse(first["idempotent"])
            self.assertTrue(second["idempotent"])
            self.assertEqual(first["fingerprint"], second["fingerprint"])
            self.assertEqual(len(store.quarantine_entries()), 1)
            self.assertNotIn(
                canary.encode("utf-8"),
                b"".join(
                    path.read_bytes()
                    for path in store.root.rglob("*")
                    if path.is_file()
                ),
            )
            self.assertEqual(_outside_fingerprint(root), outside)

    def test_atomic_failure_and_restart_remove_staging_and_orphan_objects(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            with mock.patch(
                "hapa_language.peer_snapshots.os.replace",
                side_effect=OSError(errno := 5, "fixture"),
            ):
                with self.assertRaises(OSError):
                    store.store_snapshot(
                        _snapshot(),
                        idempotency_key="replace-fails",
                        expected_replica_version=0,
                    )
            self.assertEqual(list(store.staging_root.iterdir()), [])
            self.assertEqual(store.replicas(), [])

            orphan_digest = sha256_hex(canonical_json({"orphan": True}))
            orphan = store.objects_root / orphan_digest[:2] / (orphan_digest + ".json")
            orphan.parent.mkdir(mode=0o700)
            orphan.write_text(canonical_json({"orphan": True}), encoding="utf-8")
            stage = store.staging_root / ("stage-" + "a" * 32 + ".tmp")
            stage.write_bytes(b"interrupted")
            reopened = PeerSnapshotStore(temporary)
            self.assertFalse(orphan.exists())
            self.assertFalse(stage.exists())
            self.assertEqual(reopened.replicas(), [])

    def test_reorder_and_restart_produce_identical_snapshot_bytes(self):
        objects = [_object("a"), _object("b", kind="registry_entry")]
        snapshots = []
        for order in itertools.permutations(objects):
            snapshot = _snapshot(objects=list(order), heads=[item["digest"] for item in order])
            with tempfile.TemporaryDirectory() as temporary:
                store = PeerSnapshotStore(temporary)
                receipt = store.store_snapshot(
                    snapshot,
                    idempotency_key="permutation",
                    expected_replica_version=0,
                )
                path = store._object_path(receipt["snapshot_digest"])
                before = path.read_bytes()
                after = PeerSnapshotStore(temporary)._object_path(
                    receipt["snapshot_digest"]
                ).read_bytes()
                self.assertEqual(before, after)
                snapshots.append((receipt["snapshot_digest"], before))
        self.assertEqual(len({item[0] for item in snapshots}), 1)
        self.assertEqual(len({item[1] for item in snapshots}), 1)


class PeerSnapshotSafetyTests(unittest.TestCase):
    def test_foreign_future_and_corrupt_databases_are_refused_without_mutation(self):
        cases = (
            ("foreign", 12345, STORAGE_SCHEMA_VERSION),
            ("future", APPLICATION_ID, STORAGE_SCHEMA_VERSION + 1),
        )
        for name, application_id, user_version in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                PeerSnapshotStore(temporary)
                path = Path(temporary) / "peer-snapshots" / "peer-snapshots.sqlite3"
                connection = sqlite3.connect(str(path))
                try:
                    connection.execute("PRAGMA application_id = %d" % application_id)
                    connection.execute("PRAGMA user_version = %d" % user_version)
                    connection.commit()
                finally:
                    connection.close()
                before = _peer_tree(temporary)
                with self.assertRaises(PeerSnapshotError):
                    PeerSnapshotStore(temporary)
                self.assertEqual(_peer_tree(temporary), before)

        with tempfile.TemporaryDirectory() as temporary:
            peer = Path(temporary) / "peer-snapshots"
            peer.mkdir()
            database = peer / "peer-snapshots.sqlite3"
            database.write_bytes(b"not a sqlite database")
            before = _peer_tree(temporary)
            with self.assertRaises(PeerSnapshotError) as caught:
                PeerSnapshotStore(temporary)
            self.assertEqual(caught.exception.code, "database_corrupt")
            self.assertEqual(_peer_tree(temporary), before)

    def test_symlinks_hardlinks_nonregular_entries_and_object_collisions_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            peer = Path(temporary) / "peer-snapshots"
            peer.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(PeerSnapshotError) as caught:
                PeerSnapshotStore(temporary)
            self.assertEqual(caught.exception.code, "unsafe_path")

        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            store = PeerSnapshotStore(temporary)
            external = Path(outside) / "target"
            external.write_bytes(b"preserve")
            prefix = store.objects_root / "aa"
            prefix.symlink_to(outside, target_is_directory=True)
            before = external.read_bytes()
            with self.assertRaises(PeerSnapshotError) as caught:
                PeerSnapshotStore(temporary)
            self.assertEqual(caught.exception.code, "unsafe_object_entry")
            self.assertEqual(external.read_bytes(), before)

        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            payload = canonical_json({"collision": "expected"}).encode("utf-8")
            digest = sha256_hex(payload)
            path = store._object_path(digest)
            path.parent.mkdir(mode=0o700)
            path.write_bytes(b"different immutable bytes")
            with store._exclusive_lock(), self.assertRaises(PeerSnapshotError) as caught:
                store._write_object_locked(digest, payload)
            self.assertEqual(caught.exception.code, "immutable_object_collision")
            self.assertEqual(path.read_bytes(), b"different immutable bytes")

    def test_state_root_must_exist_and_is_never_created_by_the_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing-state-root"
            with self.assertRaises(PeerSnapshotError) as caught:
                PeerSnapshotStore(missing)
            self.assertEqual(caught.exception.code, "unsafe_path")
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
