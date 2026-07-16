import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.corpus import CorpusError, CorpusStore
from hapa_language.opportunity_registry import (
    ACTION_SCHEMA,
    OpportunityDecisionRegistry,
    OpportunityRegistryError,
    stable_action_id,
    validate_triage_action,
)
from hapa_language.storage import Storage


def sha(value):
    return hashlib.sha256(value).hexdigest()


def opportunity():
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": "opportunity:en-it:fixture-1",
        "source_language": "en",
        "target_language": "it",
        "source_lexical_sense_id": "sense:en:fixture-1:v1",
        "target_realization": "free_paraphrase",
        "snapshot_ids": ["snapshot:wikidict:fixture:v1"],
        "signal_ids": ["signal:fixture:1"],
        "lexical_evidence_ids": ["evidence:lexical:1"],
        "usage_evidence_ids": ["evidence:usage:1"],
        "counterevidence_ids": [],
        "evidence_obligations": [],
        "method": "fixture_method",
        "method_version": "fixture-method-v1",
        "truth_status": "lexical_gap_hypothesis",
        "review_status": "bilingual_review_required",
        "evidence_sha256": sha(b"evidence"),
        "lineage_sha256": sha(b"lineage"),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {"x-fixture": True},
    }


def action(sequence=1, name="needs_evidence", *, key=None, evidence=None, **updates):
    opportunity_id = "opportunity:en-it:fixture-1"
    idempotency_key = key or "triage-key:%d" % sequence
    value = {
        "schema_version": ACTION_SCHEMA,
        "action_id": stable_action_id(opportunity_id, idempotency_key),
        "opportunity_id": opportunity_id,
        "sequence": sequence,
        "expected_version": sequence - 1,
        "idempotency_key": idempotency_key,
        "occurred_at": "2026-07-16T%02d:00:00.000Z" % sequence,
        "actor_id": "curator:fixture",
        "action": name,
        "reason_code": "reason:fixture:%s" % name,
        "evidence_ids": list(evidence or []),
        "privacy_class": "local_private",
        "export_class": "never",
        "publication_side_effect": False,
        "accepted_for_teaching": False,
        "extensions": {"x-note": "local fixture"},
    }
    value.update(updates)
    return value


class OpportunityRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.storage = Storage(self.root)
        self.corpus = CorpusStore(self.root)
        self.corpus.put_opportunity(opportunity())
        self.registry = OpportunityDecisionRegistry(self.storage, self.corpus)

    def tearDown(self):
        self.corpus.close()
        self.temporary.cleanup()

    def test_action_contract_is_closed_cas_bound_and_candidate_only(self):
        normalized = validate_triage_action(action())
        self.assertEqual(normalized["privacy_class"], "local_private")
        self.assertEqual(normalized["export_class"], "never")
        self.assertFalse(normalized["publication_side_effect"])
        self.assertFalse(normalized["accepted_for_teaching"])
        bad = action(sequence=2)
        bad["expected_version"] = 0
        with self.assertRaisesRegex(OpportunityRegistryError, "sequence_cas"):
            validate_triage_action(bad)
        unexpected = action()
        unexpected["accepted"] = True
        with self.assertRaisesRegex(OpportunityRegistryError, "unknown fields"):
            validate_triage_action(unexpected)
        with self.assertRaisesRegex(OpportunityRegistryError, "requires at least one"):
            validate_triage_action(action(name="mark_card_candidate"))

    def test_append_retry_history_cas_and_storage_immutability(self):
        first = self.registry.record(action())
        retried = self.registry.record(action())
        self.assertEqual(first["event_id"], retried["event_id"])
        self.assertFalse(first["ledger_idempotent"])
        self.assertTrue(retried["ledger_idempotent"])
        second_action = action(
            sequence=2,
            name="mark_card_candidate",
            evidence=["evidence:lexical:1", "evidence:usage:1"],
        )
        second = self.registry.record(second_action)
        self.assertEqual(second["triage_status"], "card_candidate_ready")
        history = self.registry.history(opportunity()["opportunity_id"])
        self.assertEqual([item["action"]["sequence"] for item in history], [1, 2])
        self.assertTrue(all(item["event"]["privacy_class"] == "local_private" for item in history))
        self.assertTrue(all(item["event"]["export_class"] == "never" for item in history))
        self.assertTrue(self.registry.audit()["ok"])

        stale = action(sequence=2, key="triage-key:stale")
        with self.assertRaisesRegex(OpportunityRegistryError, "compare_and_set"):
            self.registry.record(stale)
        conflict = action()
        conflict["reason_code"] = "reason:different"
        with self.assertRaisesRegex(OpportunityRegistryError, "idempotency_conflict"):
            self.registry.record(conflict)

        connection = self.storage.connect("private")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE events SET actor_id='attacker'")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM events")
        finally:
            connection.close()

    def test_crash_after_append_retries_and_completes_projection(self):
        with mock.patch.object(
            self.corpus,
            "put_triage_input",
            side_effect=CorpusError("fixture projection outage"),
        ):
            with self.assertRaisesRegex(OpportunityRegistryError, "projection_pending"):
                self.registry.record(action())
        self.assertEqual(len(self.registry.history(opportunity()["opportunity_id"])), 1)
        recovered = self.registry.record(action())
        self.assertTrue(recovered["ledger_idempotent"])
        self.assertTrue(self.registry.audit()["ok"])

    def test_rebuild_into_fresh_projection_preserves_history_and_rescan(self):
        self.registry.record(action())
        self.registry.record(action(sequence=2, name="defer"))
        # An exact rescan cannot erase the stable opportunity or its decisions.
        self.corpus.put_opportunity(opportunity())
        self.corpus.rebuild_current_projection()
        self.assertEqual(len(self.registry.history(opportunity()["opportunity_id"])), 2)

        with tempfile.TemporaryDirectory() as fresh_root:
            fresh = CorpusStore(fresh_root)
            try:
                fresh.put_opportunity(opportunity())
                replay = OpportunityDecisionRegistry(self.storage, fresh)
                receipt = replay.rebuild_projection(opportunity()["opportunity_id"])
                self.assertEqual(receipt["decision_count"], 2)
                self.assertEqual(receipt["applied_count"], 2)
                self.assertTrue(replay.audit(opportunity()["opportunity_id"])["ok"])
                current = replay._corpus_current(opportunity()["opportunity_id"])
                self.assertEqual(current["decision_version"], 2)
                self.assertEqual(current["triage_status"], "deferred")
            finally:
                fresh.close()

    def test_audit_detects_corpus_and_event_tamper_and_rebuild_repairs_derived_view(self):
        self.registry.record(action())
        projection_id = self.storage.projection("private", self.registry.history(
            opportunity()["opportunity_id"]
        )[0]["event"]["payload"]["projection"]["object_id"])["object_id"]
        connection = self.storage.connect("private")
        try:
            connection.execute(
                "UPDATE projections SET state_json=? WHERE object_id=?",
                (json.dumps({"tampered": True}), projection_id),
            )
        finally:
            connection.close()
        self.assertFalse(self.registry.audit()["ok"])
        self.registry.rebuild_projection()
        self.assertTrue(self.registry.audit()["ok"])

        connection = self.corpus.connect()
        try:
            connection.execute(
                "UPDATE opportunity_triage_inputs SET triage_status='forged' WHERE opportunity_id=?",
                (opportunity()["opportunity_id"],),
            )
        finally:
            connection.close()
        audit = self.registry.audit()
        self.assertFalse(audit["ok"])
        self.assertTrue(any("corpus_projection_mismatch" in item for item in audit["errors"]))
        with self.assertRaisesRegex(OpportunityRegistryError, "projection_divergence"):
            self.registry.rebuild_projection()

    def test_audit_detects_coordinated_event_envelope_tamper(self):
        self.registry.record(action())
        connection = self.storage.connect("private")
        try:
            connection.execute("DROP TRIGGER events_no_update")
            envelope = json.loads(
                connection.execute("SELECT envelope_json FROM events").fetchone()[0]
            )
            envelope["payload"]["action"]["reason_code"] = "reason:forged"
            connection.execute(
                "UPDATE events SET envelope_json=?",
                (json.dumps(envelope, separators=(",", ":"), sort_keys=True),),
            )
        finally:
            connection.close()
        self.assertFalse(self.registry.audit()["ok"])
        with self.assertRaisesRegex(OpportunityRegistryError, "ledger_tamper"):
            self.registry.rebuild_projection()

    def test_orphan_corpus_decision_is_not_mistaken_for_event_history(self):
        self.corpus.put_triage_input(
            {
                "opportunity_id": opportunity()["opportunity_id"],
                "decision_event_id": "event:orphan:1",
                "decision_version": 1,
                "triage_status": "forged",
                "decision_sha256": sha(b"orphan"),
            }
        )
        audit = self.registry.audit()
        self.assertFalse(audit["ok"])
        self.assertTrue(any("orphan_corpus_projection" in item for item in audit["errors"]))
        with self.assertRaisesRegex(OpportunityRegistryError, "projection_divergence"):
            self.registry.rebuild_projection()


if __name__ == "__main__":
    unittest.main()
