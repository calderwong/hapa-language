import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.domain.conflicts import project_artifact_conflicts
from hapa_language.events import canonical_json
from hapa_language.service import (
    HapaLanguageService,
    LINEAGE_ACTION_COMMAND_SCHEMA,
    ServiceError,
)
from hapa_language.sync_runtime import PeerSyncRuntime
from tests.test_sync_runtime import FakeHypercoreAdapter


ROOT = Path(__file__).resolve().parents[1]


class LineageSigner:
    def __init__(self, key_id="test:lineage-origin"):
        self.key_id = key_id

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return "test-signature:" + message.decode("ascii")

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and signature == self.sign(message)


class LineageWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.temporary.name,
            identity_signer=LineageSigner(),
            sync_runtime=None,
        )
        workbench = self.service.lineage_conflicts()
        self.root = next(
            ref
            for ref in workbench["available_artifact_refs"]
            if ref["artifact_kind"] == "card_manifest"
        )
        self.projection_digest = workbench["projection_digest"]

    def tearDown(self):
        self.temporary.cleanup()

    def command(self, suffix, projection_digest=None):
        return {
            "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
            "action": "fork",
            "actor_id": "actor:lineage-test",
            "card_id": self.root["artifact_id"],
            "card_version": self.root["version"],
            "inputs": [copy.deepcopy(self.root)],
            "result": {
                "artifact_kind": self.root["artifact_kind"],
                "artifact_id": "urn:hapa:language:test-branch:" + suffix,
                "version": "1.0.0",
                "digest": ("1" if suffix == "one" else "2") * 64,
            },
            "scope": None,
            "evidence_refs": [],
            "governance_ref": None,
            "presentation": None,
            "expected_projection_digest": (
                projection_digest or self.projection_digest
            ),
        }

    def create_action(self, suffix="one", key="lineage-fork-one"):
        return self.service.lineage_action_create(
            self.command(suffix), key
        )

    def create_two_forks(self):
        first = self.create_action()
        second = self.service.lineage_action_create(
            self.command("two", first["projection_digest"]),
            "lineage-fork-two",
        )
        return first, second

    def test_two_origin_sibling_forks_coexist_with_exact_cas(self):
        first = self.service.lineage_action_create(
            self.command("one"), "lineage-fork-one"
        )
        second = self.service.lineage_action_create(
            self.command("two", first["projection_digest"]),
            "lineage-fork-two",
        )

        self.assertEqual(first["record"]["custody_state"], "local_private")
        self.assertEqual(second["record"]["custody_state"], "local_private")
        workbench = self.service.lineage_conflicts()
        self.assertEqual(workbench["status"], "conflicted")
        self.assertEqual(workbench["conflict_count"], 1)
        self.assertEqual(workbench["custody_summary"]["peer_observed"], 0)
        self.assertEqual(
            workbench["peer_observation_status"],
            "not_materialized_by_resident_workbench",
        )
        heads = workbench["conflicts"][0]["active_heads"]
        head_ids = {item["artifact_id"] for item in heads}
        self.assertIn("urn:hapa:language:test-branch:one", head_ids)
        self.assertIn("urn:hapa:language:test-branch:two", head_ids)
        self.assertEqual(len(self.service.storage.events("private")), 2)
        self.assertEqual(self.service.storage.events("public"), [])

    def test_stale_projection_and_changed_idempotency_payload_do_not_write(self):
        first = self.service.lineage_action_create(
            self.command("one"), "lineage-fork-one"
        )
        before = len(self.service.storage.events("private"))
        with self.assertRaises(ServiceError) as stale:
            self.service.lineage_action_create(
                self.command("two"), "lineage-fork-two"
            )
        self.assertEqual(stale.exception.code, "stale_projection")
        self.assertEqual(len(self.service.storage.events("private")), before)

        replay = self.service.lineage_action_create(
            self.command("one"), "lineage-fork-one"
        )
        self.assertTrue(replay["mutation_receipt"]["idempotent"])
        changed = self.command("two", first["projection_digest"])
        with self.assertRaises(ServiceError) as conflict:
            self.service.lineage_action_create(changed, "lineage-fork-one")
        self.assertEqual(conflict.exception.code, "idempotency_conflict")
        self.assertEqual(len(self.service.storage.events("private")), before)

    def test_queue_publication_is_receipt_only_and_local_unacknowledged(self):
        created = self.create_action()
        action_id = created["record"]["action_id"]
        published = self.service.lineage_publish(
            {
                "action_id": action_id,
                "expected_version": 1,
                "mode": "queue",
            },
            "lineage-publish-one",
        )

        self.assertEqual(published["status"], "queued")
        self.assertEqual(
            published["record"]["custody_state"], "local_unacknowledged"
        )
        self.assertFalse(published["publication"]["acknowledged"])
        public = self.service.storage.events("public")
        self.assertEqual(len(public), 1)
        self.assertEqual(
            public[0]["payload"], created["record"]["receipt"]
        )
        self.assertEqual(public[0]["export_class"], "public_feed")
        self.assertEqual(len(self.service.storage.pending_publications()), 1)
        self.assertEqual(len(self.service.storage.events("private")), 2)

    def test_push_claims_acknowledgement_only_after_verified_receipt(self):
        created = self.create_action()
        adapter = FakeHypercoreAdapter()
        self.service.sync_runtime = PeerSyncRuntime(
            self.service.state_root,
            storage=self.service.storage,
            adapter=adapter,
        )
        published = self.service.lineage_publish(
            {
                "action_id": created["record"]["action_id"],
                "expected_version": 1,
                "mode": "push",
            },
            "lineage-push-one",
        )

        self.assertEqual(published["status"], "acknowledged")
        self.assertEqual(published["record"]["custody_state"], "acknowledged")
        receipt = published["publication"]["receipt"]
        self.assertEqual(receipt["event_id"], published["publication"]["event_id"])
        self.assertEqual(
            receipt["digest"], self.service.storage.events("public")[0]["digest"]
        )
        self.assertTrue(
            self.service.storage.publication_state(receipt["event_id"])[
                "acknowledged"
            ]
        )

    def test_publication_crash_gap_reconciles_deterministic_outbox_custody(self):
        created = self.create_action()
        action_id = created["record"]["action_id"]
        original_mutate = self.service._mutate

        def injected_failure(operation, *args, **kwargs):
            if operation == "lineage.publish":
                raise ServiceError(
                    "injected_publish_failure", "injected publish failure", 503
                )
            return original_mutate(operation, *args, **kwargs)

        with mock.patch.object(
            self.service, "_mutate", side_effect=injected_failure
        ):
            with self.assertRaises(ServiceError) as failed:
                self.service.lineage_publish(
                    {
                        "action_id": action_id,
                        "expected_version": 1,
                        "mode": "queue",
                    },
                    "lineage-publish-crash-gap",
                )
        self.assertEqual(failed.exception.code, "injected_publish_failure")
        self.assertEqual(len(self.service.storage.events("public")), 1)
        self.assertEqual(len(self.service.storage.pending_publications()), 1)
        record = self.service.lineage_actions()["actions"][0]
        self.assertEqual(record["custody_state"], "local_unacknowledged")
        self.assertIsNotNone(record["public_event_id"])
        self.assertEqual(record["version"], 1)

        recovered = self.service.lineage_publish(
            {
                "action_id": action_id,
                "expected_version": 1,
                "mode": "queue",
            },
            "lineage-publish-crash-gap",
        )
        self.assertEqual(recovered["status"], "queued")
        self.assertEqual(recovered["record"]["version"], 2)
        self.assertEqual(len(self.service.storage.events("public")), 1)
        self.assertEqual(len(self.service.storage.pending_publications()), 1)

    def test_private_feed_and_latest_state_ignore_clock_regression(self):
        with mock.patch(
            "hapa_language.events.utc_now",
            return_value="2030-01-01T00:00:00.000Z",
        ):
            created = self.create_action()
        with mock.patch(
            "hapa_language.events.utc_now",
            return_value="2020-01-01T00:00:00.000Z",
        ):
            published = self.service.lineage_publish(
                {
                    "action_id": created["record"]["action_id"],
                    "expected_version": 1,
                    "mode": "queue",
                },
                "lineage-clock-regression-publish",
            )
        self.assertEqual(published["record"]["version"], 2)
        listed = self.service.lineage_actions()["actions"][0]
        self.assertEqual(listed["version"], 2)
        self.assertEqual(listed["custody_state"], "local_unacknowledged")

        with mock.patch(
            "hapa_language.events.utc_now",
            return_value="2010-01-01T00:00:00.000Z",
        ):
            trusted = self.service.lineage_trust_set(
                {
                    "key_id": "peer:clock-regression",
                    "state": "trusted",
                    "reason_code": "manual_review",
                    "expected_version": 0,
                },
                "lineage-clock-regression-trust",
            )
        self.assertEqual(trusted["trust"]["version"], 1)
        self.assertEqual(self.service.storage.quarantine("private"), [])
        feed = self.service.storage.events(
            "private", feed_id="hapa.language.private.local"
        )
        self.assertEqual(
            [event["feed_sequence"] for event in feed], [0, 1, 2]
        )
        self.assertEqual(
            [event["occurred_at"] for event in feed],
            [
                "2030-01-01T00:00:00.000Z",
                "2020-01-01T00:00:00.000Z",
                "2010-01-01T00:00:00.000Z",
            ],
        )

    def test_origin_scopes_global_lineage_and_publication_identities(self):
        shared_action_key = "shared-peer-action-key"
        first_command = self.command("one")
        first = self.service.lineage_action_create(
            first_command, shared_action_key
        )

        peer_state = Path(self.temporary.name) / "peer-b"
        peer = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=peer_state,
            identity_signer=LineageSigner("test:lineage-origin-b"),
            sync_runtime=None,
        )
        peer_projection = peer.lineage_conflicts()
        self.assertEqual(
            peer_projection["projection_digest"], self.projection_digest
        )
        second_command = self.command(
            "two", peer_projection["projection_digest"]
        )
        second = peer.lineage_action_create(
            second_command, shared_action_key
        )

        self.assertNotEqual(
            first["record"]["action_id"], second["record"]["action_id"]
        )
        self.assertNotEqual(
            first["record"]["receipt"]["receipt_id"],
            second["record"]["receipt"]["receipt_id"],
        )
        self.assertNotEqual(
            first["record"]["receipt"]["receipt_digest"],
            second["record"]["receipt"]["receipt_digest"],
        )
        combined = project_artifact_conflicts(
            [
                first["record"]["receipt"],
                second["record"]["receipt"],
            ],
            available_artifacts=[self.root],
        )
        self.assertEqual(combined["quarantine"], [])
        self.assertEqual(len(combined["conflicts"]), 1)
        head_ids = {
            item["artifact_id"]
            for item in combined["conflicts"][0]["active_heads"]
        }
        self.assertIn("urn:hapa:language:test-branch:one", head_ids)
        self.assertIn("urn:hapa:language:test-branch:two", head_ids)

        first_published = self.service.lineage_publish(
            {
                "action_id": first["record"]["action_id"],
                "expected_version": 1,
                "mode": "queue",
            },
            "shared-peer-publish-key",
        )
        second_published = peer.lineage_publish(
            {
                "action_id": second["record"]["action_id"],
                "expected_version": 1,
                "mode": "queue",
            },
            "shared-peer-publish-key",
        )
        self.assertNotEqual(
            first_published["publication"]["event_id"],
            second_published["publication"]["event_id"],
        )
        self.assertNotEqual(
            first_published["publication"]["intent_id"],
            second_published["publication"]["intent_id"],
        )
        self.assertNotEqual(
            self.service.storage.events("public")[0]["payload"]["origin_key"],
            peer.storage.events("public")[0]["payload"]["origin_key"],
        )

        private_event_count = len(self.service.storage.events("private"))
        restarted = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.temporary.name,
            identity_signer=LineageSigner("test:rotated-lineage-origin"),
            sync_runtime=None,
        )
        replayed = restarted.lineage_action_create(
            first_command, shared_action_key
        )
        self.assertTrue(replayed["mutation_receipt"]["idempotent"])
        self.assertEqual(
            replayed["record"]["action_id"], first["record"]["action_id"]
        )
        self.assertEqual(replayed["record"]["version"], 2)
        self.assertEqual(
            len(restarted.storage.events("private")), private_event_count
        )

    def test_trust_registry_is_private_exact_key_state(self):
        public_before = len(self.service.storage.events("public"))
        updated = self.service.lineage_trust_set(
            {
                "key_id": "peer:exact-signing-key",
                "state": "trusted",
                "reason_code": "manual_review",
                "expected_version": 0,
            },
            "lineage-trust-one",
        )
        self.assertEqual(updated["trust"]["version"], 1)
        registry = self.service.lineage_trust()
        self.assertEqual(registry["states"][0]["key_id"], "peer:exact-signing-key")
        self.assertEqual(registry["policy"]["unknown"], "quarantine")
        self.assertEqual(registry["policy"]["cultural_authority"], "not_inferred")
        self.assertEqual(len(self.service.storage.events("public")), public_before)
        trust_event = self.service.storage.events("private")[-1]
        self.assertEqual(trust_event["privacy_class"], "local_private")
        self.assertEqual(trust_event["export_class"], "never")

    def test_compatible_merge_changes_only_presentation_and_retract_is_terminal(self):
        first, second = self.create_two_forks()
        before = self.service.lineage_conflicts()
        before_heads = copy.deepcopy(before["conflicts"][0]["active_heads"])
        merged = self.service.lineage_action_create(
            {
                "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                "action": "compatible_merge",
                "actor_id": "actor:lineage-test",
                "card_id": self.root["artifact_id"],
                "card_version": self.root["version"],
                "inputs": [
                    first["record"]["action"]["result"],
                    second["record"]["action"]["result"],
                ],
                "result": None,
                "presentation": {
                    "density": "comfortable",
                    "media_visibility": "auto",
                },
                "expected_projection_digest": before["projection_digest"],
            },
            "lineage-compatible-merge",
        )
        self.assertEqual(merged["record"]["action"]["action"], "merge")
        self.assertEqual(
            merged["record"]["action"]["strategy"], "presentation_mvr"
        )
        self.assertIsNone(merged["record"]["action"]["result"])
        after_merge = self.service.lineage_conflicts()
        self.assertEqual(after_merge["conflict_count"], before["conflict_count"])
        self.assertEqual(
            sorted(map(canonical_json, after_merge["conflicts"][0]["active_heads"])),
            sorted(map(canonical_json, before_heads)),
        )
        detail = self.service.lineage_conflict(
            first["record"]["action"]["result"]["artifact_id"]
        )
        self.assertTrue(detail["presentation_registers"])
        self.assertTrue(merged["record"]["action"]["inverse"]["available"])

        retracted = self.service.lineage_action_create(
            {
                "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                "action": "retract",
                "actor_id": "actor:lineage-test",
                "card_id": self.root["artifact_id"],
                "card_version": self.root["version"],
                "inputs": [first["record"]["action"]["result"]],
                "result": None,
                "expected_projection_digest": after_merge["projection_digest"],
            },
            "lineage-retract-one",
        )
        self.assertIsNone(retracted["record"]["action"]["inverse"])
        self.assertEqual(
            retracted["record"]["receipt"]["tombstone"]["state"],
            "retracted",
        )
        self.assertFalse(
            retracted["record"]["receipt"]["tombstone"][
                "protected_payload_retained"
            ]
        )
        after_retract = self.service.lineage_conflict(
            first["record"]["action"]["result"]["artifact_id"]
        )
        artifact = next(
            item
            for item in after_retract["artifacts"]
            if item["ref"] == first["record"]["action"]["result"]
        )
        self.assertEqual(artifact["lifecycle"], "retracted")

    def test_citations_and_evidence_are_bound_to_exact_card_closure(self):
        _code, _card_id, _version, _closure, evidence = (
            self.service._lineage_card_closure(self.root["artifact_id"])
        )
        cited = self.service.lineage_action_create(
            {
                "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                "action": "cite",
                "actor_id": "actor:lineage-test",
                "card_id": self.root["artifact_id"],
                "card_version": self.root["version"],
                "inputs": [evidence[0]],
                "result": None,
                "evidence_refs": [evidence[0]],
                "expected_projection_digest": self.projection_digest,
            },
            "lineage-cite-local",
        )
        self.assertEqual(cited["record"]["action"]["action"], "cite")
        before = len(self.service.storage.events("private"))
        local_keys = {canonical_json(item) for item in evidence}
        foreign = None
        for code in sorted(self.service._cards):
            for candidate in self.service._lineage_card_closure(code)[4]:
                if canonical_json(candidate) not in local_keys:
                    foreign = candidate
                    break
            if foreign is not None:
                break
        self.assertIsNotNone(foreign)
        with self.assertRaises(ServiceError) as denied:
            self.service.lineage_action_create(
                {
                    "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                    "action": "cite",
                    "actor_id": "actor:lineage-test",
                    "card_id": self.root["artifact_id"],
                    "card_version": self.root["version"],
                    "inputs": [foreign],
                    "result": None,
                    "expected_projection_digest": cited["projection_digest"],
                },
                "lineage-cite-foreign",
            )
        self.assertEqual(denied.exception.code, "lineage_reference_outside_card")
        self.assertEqual(len(self.service.storage.events("private")), before)

    def test_supersede_is_scoped_and_restart_projection_converges(self):
        scope = {
            "languages": ["ja"],
            "regions": [],
            "communities": ["review-required"],
            "age_groups": [],
            "registers": [],
            "interaction_contexts": ["candidate-lesson"],
            "media": ["text"],
            "time": {"start": None, "end": None},
        }
        result = copy.deepcopy(self.root)
        result["version"] = "1.1.0"
        result["digest"] = "7" * 64
        superseded = self.service.lineage_action_create(
            {
                "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                "action": "supersede",
                "actor_id": "actor:lineage-test",
                "card_id": self.root["artifact_id"],
                "card_version": self.root["version"],
                "inputs": [self.root],
                "result": result,
                "scope": scope,
                "expected_projection_digest": self.projection_digest,
            },
            "lineage-supersede",
        )
        self.assertEqual(superseded["record"]["action"]["scope"], scope)
        digest = self.service.lineage_conflicts()["projection_digest"]
        restarted = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.temporary.name,
            identity_signer=LineageSigner(),
            sync_runtime=None,
        )
        self.assertEqual(restarted.lineage_conflicts()["projection_digest"], digest)


if __name__ == "__main__":
    unittest.main()
