import copy
import hashlib
import json
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hapa_language.events import canonical_json, sha256_hex
from hapa_language.peer_snapshots import (
    SNAPSHOT_SCHEMA,
    PeerSnapshotConflict,
    PeerSnapshotStore,
)
from hapa_language.recovery import (
    CONTEXT_SCHEMA,
    RECOVERY_STATES,
    RecoveryCenter,
    RecoveryError,
    build_recovery_command,
    recovery_error_payload,
    unknown_recovery_context,
    validate_recovery_command,
    validate_recovery_context,
)


ROOT = Path(__file__).resolve().parents[1]


def _object(name, *, kind="card_bundle"):
    body = {"artifact_id": name, "value": "value:" + name}
    return {"kind": kind, "digest": sha256_hex(canonical_json(body)), "body": body}


def _snapshot(
    replica_id,
    *,
    version=1,
    objects=None,
    heads=None,
    ancestry=None,
    media=None,
    custody="verified",
):
    supplied = list(objects or [_object(replica_id + ":%d" % version)])
    return {
        "schema_version": SNAPSHOT_SCHEMA,
        "replica_id": replica_id,
        "replica_version": version,
        "source_peer_id": "peer:" + replica_id,
        "objects": supplied,
        "heads": list(heads if heads is not None else [supplied[-1]["digest"]]),
        "ancestry": list(ancestry or []),
        "media": list(media or []),
        "custody": {
            "transport": "hypercore",
            "feed_key": "feed:" + replica_id,
            "feed_length": version,
            "receipt_digests": [sha256_hex("receipt:%s:%d" % (replica_id, version))],
            "verification_status": custody,
        },
    }


def _context(
    *,
    network="unknown",
    resident="unknown",
    peer="unknown",
    publication="unknown",
    acknowledgement="unknown",
):
    return {
        "schema_version": CONTEXT_SCHEMA,
        "network": {"status": network, "source": "caller_supplied"},
        "resident": {"status": resident, "source": "caller_supplied"},
        "peer": {"status": peer, "source": "caller_supplied"},
        "publication_intent": {"status": publication, "source": "caller_supplied"},
        "peer_acknowledgement": {
            "status": acknowledgement,
            "source": "caller_supplied",
        },
    }


def _tree_bytes(root, *, include_peer=True):
    root = Path(root)
    rows = []
    for path in sorted(root.rglob("*"), key=lambda value: str(value.relative_to(root))):
        relative = path.relative_to(root)
        if not include_peer and relative.parts and relative.parts[0] == "peer-snapshots":
            continue
        details = path.lstat()
        if stat.S_ISREG(details.st_mode):
            payload = path.read_bytes()
        elif stat.S_ISLNK(details.st_mode):
            payload = os.readlink(path).encode("utf-8")
        else:
            payload = b""
        rows.append(
            {
                "path": str(relative),
                "kind": stat.S_IFMT(details.st_mode),
                "mode": stat.S_IMODE(details.st_mode),
                "digest": hashlib.sha256(payload).hexdigest(),
                "bytes": payload,
            }
        )
    return rows


def _store(store, snapshot, key):
    return store.store_snapshot(
        snapshot,
        idempotency_key=key,
        expected_replica_version=snapshot["replica_version"] - 1,
    )


class RecoveryProjectionTests(unittest.TestCase):
    def test_projects_every_explicit_state_and_retains_exact_condition_labels(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            center = RecoveryCenter(store)

            ready = _store(store, _snapshot("ready"), "store-ready")
            unverified = _store(
                store, _snapshot("unverified", custody="unverified"), "store-unverified"
            )
            quarantined = _store(
                store,
                _snapshot("quarantined", custody="quarantined"),
                "store-quarantined",
            )

            gap_object = _object("gap:head")
            missing_parent = sha256_hex("missing-parent")
            partial_gap = _store(
                store,
                _snapshot(
                    "partial-gap",
                    objects=[gap_object],
                    ancestry=[
                        {
                            "child_digest": gap_object["digest"],
                            "parent_digest": missing_parent,
                        }
                    ],
                ),
                "store-gap",
            )

            missing_media_digest = sha256_hex("missing-media")
            partial_media = _store(
                store,
                _snapshot(
                    "partial-media",
                    media=[
                        {
                            "content_digest": missing_media_digest,
                            "required": True,
                            "availability": "missing",
                        }
                    ],
                ),
                "store-media",
            )

            left = _object("conflict:left")
            right = _object("conflict:right")
            conflict = _store(
                store,
                _snapshot(
                    "conflict",
                    objects=[left, right],
                    heads=[right["digest"], left["digest"]],
                ),
                "store-conflict",
            )

            materialized = _store(
                store, _snapshot("materialized"), "store-materialized"
            )
            store.verify(
                "materialized",
                materialized["snapshot_digest"],
                expected_replica_version=1,
                idempotency_key="verify-materialized",
            )
            store.materialize(
                "materialized",
                materialized["snapshot_digest"],
                expected_replica_version=1,
                idempotency_key="materialize-materialized",
            )

            discarded_left = _object("discarded:left")
            discarded_right = _object("discarded:right")
            discarded_parent = sha256_hex("discarded-parent")
            discarded_media = sha256_hex("discarded-media")
            discarded = _store(
                store,
                _snapshot(
                    "discarded",
                    objects=[discarded_left, discarded_right],
                    heads=[discarded_left["digest"], discarded_right["digest"]],
                    ancestry=[
                        {
                            "child_digest": discarded_left["digest"],
                            "parent_digest": discarded_parent,
                        }
                    ],
                    media=[
                        {
                            "content_digest": discarded_media,
                            "required": True,
                            "availability": "missing",
                        }
                    ],
                    custody="unverified",
                ),
                "store-discarded",
            )
            store.discard(
                "discarded",
                discarded["snapshot_digest"],
                expected_replica_version=1,
                idempotency_key="discard-discarded",
            )

            status = center.status(
                context=_context(publication="recorded", acknowledgement="none")
            )
            self.assertEqual(set(status["counts"]), set(RECOVERY_STATES))
            self.assertEqual(status["counts"], {state: 1 for state in RECOVERY_STATES})
            records = {record["state"]: record for record in status["records"]}
            self.assertEqual(set(records), set(RECOVERY_STATES))

            gap_record = records["partial-gap"]
            self.assertEqual(gap_record["snapshot_digest"], partial_gap["snapshot_digest"])
            self.assertEqual(
                gap_record["labels"]["gaps"],
                [
                    {
                        "digest": missing_parent,
                        "label": "Missing ancestry object: sha256:" + missing_parent,
                    }
                ],
            )
            media_record = records["partial-media"]
            self.assertEqual(
                media_record["labels"]["missing_media"][0]["digest"],
                missing_media_digest,
            )
            conflict_record = records["conflict"]
            self.assertEqual(
                [item["digest"] for item in conflict_record["labels"]["heads"]],
                sorted([left["digest"], right["digest"]]),
            )
            self.assertTrue(
                all(item["label"].startswith("Competing head: sha256:") for item in conflict_record["labels"]["heads"])
            )

            discarded_record = records["discarded"]
            self.assertEqual(
                discarded_record["conditions"],
                ["unverified", "partial-gap", "partial-media", "conflict", "discarded"],
            )
            self.assertEqual(discarded_record["labels"]["gaps"][0]["digest"], discarded_parent)
            self.assertEqual(
                discarded_record["labels"]["missing_media"][0]["digest"], discarded_media
            )
            self.assertTrue(discarded_record["retained_local_record"])
            self.assertTrue(discarded_record["inspectable"])
            self.assertEqual(
                records["materialized"]["truth"]["materialized_reconstruction"],
                "present",
            )
            self.assertEqual(records["ready"]["snapshot_digest"], ready["snapshot_digest"])
            self.assertEqual(records["unverified"]["snapshot_digest"], unverified["snapshot_digest"])
            self.assertEqual(
                records["quarantined"]["snapshot_digest"], quarantined["snapshot_digest"]
            )
            self.assertEqual(
                records["conflict"]["snapshot_digest"], conflict["snapshot_digest"]
            )
            self.assertEqual(
                records["partial-media"]["snapshot_digest"], partial_media["snapshot_digest"]
            )

    def test_status_and_detail_reads_are_byte_for_byte_nonmutating_and_capabilities_stay_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "database").mkdir()
            (root / "database" / "private.sqlite3").write_bytes(b"learner-ledger-sentinel")
            (root / "recommendations.json").write_bytes(b"recommendation-sentinel")
            store = PeerSnapshotStore(root)
            first = _store(store, _snapshot("replica", version=1), "store-one")
            second = _store(store, _snapshot("replica", version=2), "store-two")
            center = RecoveryCenter(store)
            context = _context(
                network="available",
                resident="unavailable",
                peer="reachable",
                publication="recorded",
                acknowledgement="unknown",
            )
            peer_before = _tree_bytes(root, include_peer=True)
            outside_before = _tree_bytes(root, include_peer=False)

            status = center.status(context=context)
            detail = center.detail(first["snapshot_digest"], context=context)

            self.assertEqual(_tree_bytes(root, include_peer=True), peer_before)
            self.assertEqual(_tree_bytes(root, include_peer=False), outside_before)
            readiness = status["external_retry_readiness"]
            self.assertTrue(readiness["network_available"])
            self.assertFalse(readiness["resident_available"])
            self.assertTrue(readiness["peer_reachable"])
            self.assertFalse(readiness["all_supplied_ready"])
            self.assertEqual(status["offline_claims"]["scope"], "stored_snapshot_reads_only")
            self.assertEqual(status["offline_claims"]["pwa"], "not_claimed")
            self.assertEqual(status["offline_claims"]["residentless"], "not_claimed")
            self.assertFalse(status["offline_claims"]["navigator_online_used"])
            self.assertEqual(detail["truth"]["publication_intent"], "recorded")
            self.assertEqual(detail["truth"]["peer_acknowledgement"], "unknown")
            self.assertEqual(detail["truth"]["local_committed_bytes"], "present")
            self.assertEqual(detail["truth"]["byte_integrity"], "validated_on_this_read")

            self.assertFalse(detail["actions"]["retry"]["eligible"])
            self.assertTrue(detail["actions"]["retry"]["requires_prior_operation"])
            self.assertTrue(detail["actions"]["rebase"]["eligible"])
            self.assertEqual(
                detail["actions"]["rebase"]["targets"],
                [
                    {
                        "snapshot_digest": second["snapshot_digest"],
                        "replica_version": 2,
                        "label": "Retained rebase target: sha256:"
                        + second["snapshot_digest"],
                    }
                ],
            )

    def test_restart_and_replica_arrival_order_produce_identical_projection(self):
        statuses = []
        snapshots = (_snapshot("alpha"), _snapshot("beta"))
        for order in (snapshots, tuple(reversed(snapshots))):
            with tempfile.TemporaryDirectory() as temporary:
                store = PeerSnapshotStore(temporary)
                for snapshot in order:
                    _store(store, copy.deepcopy(snapshot), "store:" + snapshot["replica_id"])
                before = RecoveryCenter(store).status(context=unknown_recovery_context())
                after = RecoveryCenter(PeerSnapshotStore(temporary)).status(
                    context=unknown_recovery_context()
                )
                self.assertEqual(before, after)
                statuses.append(before)
        self.assertEqual(statuses[0], statuses[1])


class RecoveryCommandTests(unittest.TestCase):
    def test_dispatch_replay_stale_cas_and_changed_key_payload_are_safe_and_truthful(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "database").mkdir()
            (root / "database" / "public.sqlite3").write_bytes(b"publication-sentinel")
            (root / "recommendations.json").write_bytes(b"recommendation-sentinel")
            outside = _tree_bytes(root, include_peer=False)
            store = PeerSnapshotStore(root)
            receipt = _store(store, _snapshot("alpha"), "store-alpha")
            center = RecoveryCenter(store)
            verify = build_recovery_command(
                "verify",
                idempotency_key="verify-alpha",
                replica_id="alpha",
                expected_replica_version=1,
                snapshot_digest=receipt["snapshot_digest"],
            )
            first = center.dispatch(verify)
            replay = center.dispatch(verify)
            self.assertFalse(first["result"]["idempotent"])
            self.assertTrue(first["effects"]["peer_snapshot_command_recorded"])
            self.assertTrue(replay["result"]["idempotent"])
            self.assertFalse(replay["effects"]["peer_snapshot_command_recorded"])
            for name, value in first["effects"].items():
                if name != "peer_snapshot_command_recorded":
                    self.assertFalse(value, name)

            retry = build_recovery_command(
                "retry",
                idempotency_key="retry-verify-alpha",
                replica_id="alpha",
                expected_replica_version=1,
                prior_operation_id=first["result"]["operation_id"],
            )
            retried = center.dispatch(retry)
            retried_replay = center.dispatch(retry)
            self.assertEqual(retried["result"]["operation"], "retry")
            self.assertFalse(retried["effects"]["network_attempted"])
            self.assertFalse(retried["effects"]["sync_started"])
            self.assertTrue(retried_replay["result"]["idempotent"])

            changed = build_recovery_command(
                "materialize",
                idempotency_key="verify-alpha",
                replica_id="alpha",
                expected_replica_version=1,
                snapshot_digest=receipt["snapshot_digest"],
            )
            before_state = store.get_snapshot(receipt["snapshot_digest"])["state"]
            with self.assertRaises(PeerSnapshotConflict) as changed_error:
                center.dispatch(changed)
            self.assertEqual(changed_error.exception.code, "idempotency_conflict")
            self.assertEqual(
                recovery_error_payload(changed_error.exception)["error"]["category"],
                "conflict",
            )

            stale = build_recovery_command(
                "verify",
                idempotency_key="stale-alpha",
                replica_id="alpha",
                expected_replica_version=0,
                snapshot_digest=receipt["snapshot_digest"],
            )
            with self.assertRaises(PeerSnapshotConflict) as stale_error:
                center.dispatch(stale)
            error = recovery_error_payload(stale_error.exception)
            self.assertEqual(error["error"]["code"], "replica_version_conflict")
            self.assertTrue(error["error"]["retryable_after_refresh"])
            self.assertTrue(all(value is False for value in error["effects"].values()))
            self.assertEqual(store.get_snapshot(receipt["snapshot_digest"])["state"], before_state)
            self.assertEqual(_tree_bytes(root, include_peer=False), outside)

            materialize = build_recovery_command(
                "materialize",
                idempotency_key="materialize-alpha",
                replica_id="alpha",
                expected_replica_version=1,
                snapshot_digest=receipt["snapshot_digest"],
            )
            materialized = center.dispatch(materialize)
            self.assertEqual(materialized["result"]["operation"], "materialize")
            self.assertEqual(
                center.detail(
                    receipt["snapshot_digest"], context=unknown_recovery_context()
                )["state"],
                "materialized",
            )
            discard = build_recovery_command(
                "discard",
                idempotency_key="discard-alpha",
                replica_id="alpha",
                expected_replica_version=1,
                snapshot_digest=receipt["snapshot_digest"],
            )
            discarded = center.dispatch(discard)
            self.assertEqual(discarded["result"]["operation"], "discard")
            self.assertEqual(
                center.detail(
                    receipt["snapshot_digest"], context=unknown_recovery_context()
                )["state"],
                "discarded",
            )
            self.assertEqual(_tree_bytes(root, include_peer=False), outside)

    def test_unverified_and_materialize_before_verify_errors_do_not_overclaim(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            unverified = _store(
                store, _snapshot("unverified", custody="unverified"), "store-unverified"
            )
            ready = _store(store, _snapshot("ready"), "store-ready")
            center = RecoveryCenter(store)

            command = build_recovery_command(
                "verify",
                idempotency_key="verify-unverified",
                replica_id="unverified",
                expected_replica_version=1,
                snapshot_digest=unverified["snapshot_digest"],
            )
            with self.assertRaises(PeerSnapshotConflict) as caught:
                center.dispatch(command)
            payload = recovery_error_payload(caught.exception)
            self.assertEqual(payload["error"]["code"], "snapshot_not_verifiable")
            self.assertFalse(payload["error"]["retryable_after_refresh"])
            self.assertEqual(
                center.detail(
                    unverified["snapshot_digest"], context=unknown_recovery_context()
                )["state"],
                "unverified",
            )

            premature = build_recovery_command(
                "materialize",
                idempotency_key="premature-materialize",
                replica_id="ready",
                expected_replica_version=1,
                snapshot_digest=ready["snapshot_digest"],
            )
            before = store.get_snapshot(ready["snapshot_digest"])["state"]
            with self.assertRaises(PeerSnapshotConflict) as caught:
                center.dispatch(premature)
            self.assertEqual(caught.exception.code, "snapshot_not_verified")
            self.assertEqual(store.get_snapshot(ready["snapshot_digest"])["state"], before)

    def test_command_and_context_contracts_are_closed_and_never_infer_acknowledgement(self):
        for operation in ("init", "select", "pull", "publish", "recommend"):
            with self.subTest(operation=operation), self.assertRaises(RecoveryError) as caught:
                build_recovery_command(
                    operation,
                    idempotency_key="blocked",
                    replica_id="alpha",
                    expected_replica_version=0,
                )
            self.assertEqual(caught.exception.code, "command_operation")

        valid = build_recovery_command(
            "discard",
            idempotency_key="discard",
            replica_id="alpha",
            expected_replica_version=1,
            snapshot_digest="0" * 64,
        )
        unknown = dict(valid)
        unknown["network"] = "available"
        with self.assertRaises(RecoveryError) as caught:
            validate_recovery_command(unknown)
        self.assertEqual(caught.exception.code, "command_fields")
        with self.assertRaises(RecoveryError) as caught:
            build_recovery_command(
                "verify",
                idempotency_key="irrelevant-field",
                replica_id="alpha",
                expected_replica_version=1,
                snapshot_digest="0" * 64,
                prior_operation_id="urn:hapa:language:peer-operation:" + "1" * 64,
            )
        self.assertEqual(caught.exception.code, "command_fields")

        independent = validate_recovery_context(
            _context(
                network="available",
                resident="unknown",
                peer="unreachable",
                publication="recorded",
                acknowledgement="unknown",
            )
        )
        self.assertEqual(independent["peer"]["status"], "unreachable")
        self.assertEqual(independent["peer_acknowledgement"]["status"], "unknown")
        contradictory = _context(publication="none", acknowledgement="acknowledged")
        with self.assertRaises(RecoveryError) as caught:
            validate_recovery_context(contradictory)
        self.assertEqual(caught.exception.code, "context_conflict")

    def test_rebase_requires_an_exact_distinct_retained_target_and_retry_needs_prior_operation(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PeerSnapshotStore(temporary)
            first = _store(store, _snapshot("alpha", version=1), "store-alpha-one")
            center = RecoveryCenter(store)
            detail = center.detail(first["snapshot_digest"], context=unknown_recovery_context())
            self.assertFalse(detail["actions"]["rebase"]["eligible"])
            self.assertEqual(detail["actions"]["rebase"]["targets"], [])
            self.assertFalse(detail["actions"]["retry"]["eligible"])
            self.assertTrue(detail["actions"]["retry"]["requires_prior_operation"])

            second = _store(store, _snapshot("alpha", version=2), "store-alpha-two")
            detail = center.detail(first["snapshot_digest"], context=unknown_recovery_context())
            self.assertTrue(detail["actions"]["rebase"]["eligible"])
            self.assertEqual(
                [target["snapshot_digest"] for target in detail["actions"]["rebase"]["targets"]],
                [second["snapshot_digest"]],
            )
            rebase = build_recovery_command(
                "rebase",
                idempotency_key="rebase-alpha-one",
                replica_id="alpha",
                expected_replica_version=2,
                snapshot_digest=first["snapshot_digest"],
                target_snapshot_digest=second["snapshot_digest"],
            )
            rebased = center.dispatch(rebase)
            self.assertEqual(rebased["result"]["operation"], "rebase")
            discard_target = build_recovery_command(
                "discard",
                idempotency_key="discard-alpha-two",
                replica_id="alpha",
                expected_replica_version=2,
                snapshot_digest=second["snapshot_digest"],
            )
            center.dispatch(discard_target)
            detail = center.detail(first["snapshot_digest"], context=unknown_recovery_context())
            self.assertFalse(detail["actions"]["rebase"]["eligible"])
            self.assertEqual(detail["actions"]["rebase"]["targets"], [])
            unavailable = build_recovery_command(
                "rebase",
                idempotency_key="rebase-discarded",
                replica_id="alpha",
                expected_replica_version=2,
                snapshot_digest=first["snapshot_digest"],
                target_snapshot_digest=second["snapshot_digest"],
            )
            with self.assertRaises(PeerSnapshotConflict) as caught:
                center.dispatch(unavailable)
            self.assertEqual(caught.exception.code, "rebase_target_unavailable")

    def test_rebase_rechecks_live_target_inside_store_transaction_after_interleaved_discard(self):
        class PausingRebaseStore(PeerSnapshotStore):
            def __init__(self, state_root, entered, resume):
                super().__init__(state_root)
                self._entered = entered
                self._resume = resume
                self._pause_once = True

            def apply_command(self, command):
                if command.get("operation") == "rebase" and self._pause_once:
                    self._pause_once = False
                    self._entered.set()
                    if not self._resume.wait(timeout=5):
                        raise AssertionError("timed out waiting for interleaved discard")
                return super().apply_command(command)

        with tempfile.TemporaryDirectory() as temporary:
            writer = PeerSnapshotStore(temporary)
            source = _store(writer, _snapshot("alpha", version=1), "store-alpha-one")
            target = _store(writer, _snapshot("alpha", version=2), "store-alpha-two")
            entered = threading.Event()
            resume = threading.Event()
            center = RecoveryCenter(PausingRebaseStore(temporary, entered, resume))
            raced = build_recovery_command(
                "rebase",
                idempotency_key="rebase-race",
                replica_id="alpha",
                expected_replica_version=2,
                snapshot_digest=source["snapshot_digest"],
                target_snapshot_digest=target["snapshot_digest"],
            )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(center.dispatch, raced)
                self.assertTrue(entered.wait(timeout=5))
                try:
                    writer.discard(
                        "alpha",
                        target["snapshot_digest"],
                        expected_replica_version=2,
                        idempotency_key="discard-race-target",
                    )
                finally:
                    resume.set()
                with self.assertRaises(PeerSnapshotConflict) as caught:
                    future.result(timeout=5)

            self.assertEqual(caught.exception.code, "rebase_target_unavailable")
            self.assertTrue(writer.get_snapshot(target["snapshot_digest"])["state"]["discarded"])
            self.assertIsNone(
                writer.get_snapshot(source["snapshot_digest"])["state"]["rebase_target_digest"]
            )

            # The failed transaction did not consume the idempotency key. Only
            # the new snapshot commit advances the replica head from 2 to 3.
            replacement = _store(
                writer, _snapshot("alpha", version=3), "store-alpha-three"
            )
            recovered = build_recovery_command(
                "rebase",
                idempotency_key="rebase-race",
                replica_id="alpha",
                expected_replica_version=3,
                snapshot_digest=source["snapshot_digest"],
                target_snapshot_digest=replacement["snapshot_digest"],
            )
            first = center.dispatch(recovered)
            self.assertFalse(first["result"]["idempotent"])
            writer.discard(
                "alpha",
                replacement["snapshot_digest"],
                expected_replica_version=3,
                idempotency_key="discard-replacement",
            )
            replay = center.dispatch(recovered)
            self.assertTrue(replay["result"]["idempotent"])


class RecoverySchemaTests(unittest.TestCase):
    def test_recovery_schemas_are_closed_json_schema_2020_12_contracts(self):
        names = (
            "recovery-context.schema.json",
            "recovery-command.schema.json",
            "recovery-record.schema.json",
            "recovery-status.schema.json",
            "recovery-dispatch.schema.json",
            "recovery-error.schema.json",
        )
        for name in names:
            with self.subTest(schema=name):
                schema = json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
                self.assertEqual(
                    schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
                )
                self.assertTrue(schema["$id"].endswith("/" + name))
                self.assertIn("additionalProperties", canonical_json(schema))

        context_schema = json.loads(
            (ROOT / "schemas/recovery-context.schema.json").read_text(encoding="utf-8")
        )
        self.assertFalse(context_schema["additionalProperties"])
        record_schema = json.loads(
            (ROOT / "schemas/recovery-record.schema.json").read_text(encoding="utf-8")
        )
        self.assertFalse(record_schema["additionalProperties"])
        self.assertEqual(
            set(record_schema["$defs"]["state"]["enum"]), set(RECOVERY_STATES)
        )


if __name__ == "__main__":
    unittest.main()
