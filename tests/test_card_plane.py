import ast
import copy
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import hapa_language.card_plane as card_plane_contract
from hapa_language.backup import BackupError
from hapa_language.card_plane import (
    ORIGIN_NODE,
    build_anvil_validation_report,
    build_export_package,
    digest,
    validate_card_envelope,
    validate_export_package,
)
from hapa_language.card_plane_outbox import CardPlaneOutbox, CardPlaneOutboxError
from hapa_language.events import canonical_json
from hapa_language.service import HapaLanguageService


ROOT = Path(__file__).resolve().parents[1]


def reseal_export_package(package):
    unsigned = copy.deepcopy(package)
    unsigned.pop("package_digest", None)
    unsigned.pop("package_id", None)
    package_digest = digest(unsigned)
    package["package_digest"] = package_digest
    package["package_id"] = (
        "urn:hapa:language:card-plane-package:" + package_digest[7:]
    )


def reseal_anvil_report(report):
    unsigned = copy.deepcopy(report)
    unsigned.pop("report_digest", None)
    report["report_digest"] = digest(unsigned)


def reseal_member_event(package, index, *, copy_row_envelope=False):
    row = package["cards"][index]
    event = row["event"]
    if copy_row_envelope:
        event["payload"]["card"] = copy.deepcopy(row["envelope"])
    event["digests"]["content"] = digest(event["payload"])
    event["event_id"] = card_plane_contract._event_id(
        event["origin"]["sequence"],
        event["card_id"],
        event["event_type"],
        event["digests"]["content"],
    )
    event["digests"]["event"] = card_plane_contract._event_digest(event)
    row["member_digest"] = digest(
        {"envelope": row["envelope"], "event": event}
    )
    package["overwind_handoff"]["body"]["events"] = sorted(
        [copy.deepcopy(item["event"]) for item in package["cards"]],
        key=lambda item: (item["origin"]["sequence"], item["event_id"]),
    )
    reseal_export_package(package)


def rebuild_package_views(package):
    package["anvil_validation"] = build_anvil_validation_report(
        [row["envelope"] for row in package["cards"]]
    )
    package["overwind_handoff"]["body"]["events"] = sorted(
        [copy.deepcopy(row["event"]) for row in package["cards"]],
        key=lambda item: (item["origin"]["sequence"], item["event_id"]),
    )
    reseal_export_package(package)


def accepted_receipt(event, position=1):
    return {
        "schema": "hapa.card.ingress-response.v1",
        "ok": True,
        "outcome": "accepted",
        "event_id": event["event_id"],
        "card_id": event["card_id"],
        "revision": event["revision"]["resulting"],
        "origin_ack": {
            "node": ORIGIN_NODE,
            "sequence": event["origin"]["sequence"],
        },
        "overwind_watermark": position,
        "ledger_position": position,
        "receipt_id": "receipt:" + event["event_id"],
        "event_digest": event["digests"]["event"],
        "durable": True,
        "authoritative_backend": "postgres",
        "http_status": 201,
    }


def duplicate_receipt(event, position=1):
    return {
        "schema": "hapa.card.ingress-response.v1",
        "ok": True,
        "outcome": "idempotent_duplicate",
        "event_id": event["event_id"],
        "card_id": event["card_id"],
        "revision": event["revision"]["resulting"],
        "ledger_position": position,
        "receipt_id": "receipt:" + event["event_id"],
        "durable": True,
        "authoritative_backend": "postgres",
        "http_status": 200,
    }


class CardPlaneContractTests(unittest.TestCase):
    def records(self, state):
        service = HapaLanguageService(state_root=state, sync_runtime=None)
        return service, service._card_plane_records()

    def test_canonical_schemas_are_exact_pinned_overwind_contracts(self):
        expected = {
            "hapa-card-envelope.schema.json": "0b8e86451dea05f4665eea4d2437dcae90f52e77cfbd7499651bd329e1d66422",
            "hapa-card-event.schema.json": "c687817dee55d4364aac983d09e2c15a9aeb3a8f1319b3b7b0b424b9d710c398",
        }
        for name, digest in expected.items():
            encoded = (ROOT / "schemas" / name).read_bytes()
            self.assertEqual(hashlib.sha256(encoded).hexdigest(), digest)
            self.assertIsInstance(json.loads(encoded), dict)

    def test_delivery_eligibility_blocks_candidates_without_io_or_outbox_state(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            card_plane_root = Path(state) / "card-plane"
            self.assertFalse(card_plane_root.exists())

            with mock.patch(
                "hapa_language.service.CardPlaneOutbox",
                side_effect=AssertionError("eligibility must not open the outbox"),
            ), mock.patch(
                "hapa_language.overwind_card_client.OverwindCardClient",
                side_effect=AssertionError("eligibility must not create a client"),
            ), mock.patch.object(
                Path,
                "open",
                side_effect=AssertionError("eligibility must not read a token"),
            ):
                first = service.card_plane_delivery_eligibility()
                second = service.card_plane_delivery_eligibility()

            self.assertEqual(first, second)
            self.assertEqual(
                first["schema_version"],
                "hapa.language.overwind-card-delivery-eligibility.v1",
            )
            self.assertEqual(first["status"], "blocked")
            self.assertEqual(first["reason_code"], "review_required")
            self.assertEqual(
                first["truth_state"], "candidate_not_accepted_for_teaching"
            )
            self.assertEqual(first["catalog_count"], 10)
            self.assertEqual(first["review_required_count"], 10)
            self.assertEqual(first["eligible_event_count"], 0)
            self.assertFalse(first["network_attempted"])
            self.assertFalse(first["token_loaded"])
            self.assertFalse(first["outbox_mutated"])
            self.assertFalse(card_plane_root.exists())

    def test_export_is_byte_deterministic_and_keeps_origin_custody(self):
        with tempfile.TemporaryDirectory() as left, tempfile.TemporaryDirectory() as right:
            first, _ = self.records(left)
            second, _ = self.records(right)
            first_package = first.card_plane_export()["export"]
            second_package = second.card_plane_export()["export"]
            self.assertEqual(canonical_json(first_package), canonical_json(second_package))
            self.assertEqual(first_package["origin"]["node"], ORIGIN_NODE)
            self.assertEqual(first_package["truth_state"], "local_unacknowledged")
            self.assertFalse(first_package["overwind_handoff"]["live_mutation"])
            self.assertFalse(first_package["anvil_validation"]["live_call"])
            self.assertFalse(first_package["anvil_validation"]["forge"])
            self.assertFalse(first_package["anvil_validation"]["apply"])
            self.assertEqual(first_package["anvil_validation"]["passing"], 10)
            validate_export_package(first_package)
            for row in first_package["cards"]:
                envelope = row["envelope"]
                self.assertEqual(envelope["owner"], ORIGIN_NODE)
                self.assertEqual(envelope["truth"]["state"], "origin-authored")
                self.assertEqual(
                    envelope["timestamps"]["acknowledged_at"],
                    envelope["timestamps"]["origin_created_at"],
                )

    def test_closed_nested_envelope_contract_rejects_unknown_fields(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            envelope = copy.deepcopy(
                service.card_plane_export()["export"]["cards"][0]["envelope"]
            )
            envelope["provenance"]["subscriber_claim"] = "not-authorized"
            with self.assertRaisesRegex(ValueError, "envelope.provenance fields differ"):
                validate_card_envelope(envelope)

    def test_export_validator_rejects_resealed_handoff_contract_tampering(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            original = service.card_plane_export()["export"]

        mutations = (
            ("method", "method", "PUT"),
            ("path", "path", "/v1/cards/events"),
            ("content_type", "content_type", "text/plain"),
            ("idempotency", "idempotency", "none"),
            (
                "content_type_expectation",
                "required_headers",
                ["Authorization", "Content-Type: text/plain", "X-Hapa-Origin-Node"],
            ),
            (
                "idempotency_expectation",
                "required_headers",
                ["Authorization", "Idempotency-Key", "X-Hapa-Origin-Node"],
            ),
            ("live_mutation", "live_mutation", True),
            ("live_mutation_numeric", "live_mutation", 0),
            (
                "durable_acknowledgement",
                "acknowledgement_required",
                "http_success_only",
            ),
        )
        for name, field, replacement in mutations:
            with self.subTest(name=name):
                tampered = copy.deepcopy(original)
                tampered["overwind_handoff"][field] = replacement
                reseal_export_package(tampered)
                with self.assertRaisesRegex(
                    ValueError,
                    "Overwind handoff is not the closed offline contract",
                ):
                    validate_export_package(tampered)

    def test_export_validator_recomputes_anvil_report_from_envelopes(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            original = service.card_plane_export()["export"]

        for field, replacement in (
            ("live_call", True),
            ("live_call", 0),
            ("forge", True),
            ("forge", 0),
            ("apply", True),
            ("apply", 0),
            ("source_unchanged", False),
            ("source_unchanged", 1),
        ):
            with self.subTest(field=field):
                tampered = copy.deepcopy(original)
                tampered["anvil_validation"][field] = replacement
                reseal_anvil_report(tampered["anvil_validation"])
                reseal_export_package(tampered)
                with self.assertRaisesRegex(
                    ValueError,
                    "Anvil validation report does not match package envelopes",
                ):
                    validate_export_package(tampered)

        tampered = copy.deepcopy(original)
        result = tampered["anvil_validation"]["results"][0]
        result["ok"] = False
        result["gap_count"] = 1
        result["gaps"] = [
            {
                "requirement_id": "identity",
                "path": "identity.global_id",
                "reason": "missing",
            }
        ]
        tampered["anvil_validation"]["passing"] -= 1
        reseal_anvil_report(tampered["anvil_validation"])
        reseal_export_package(tampered)
        with self.assertRaisesRegex(
            ValueError,
            "Anvil validation report does not match package envelopes",
        ):
            validate_export_package(tampered)

        numeric = copy.deepcopy(original)
        numeric["anvil_validation"]["results"][0]["ok"] = 1
        reseal_anvil_report(numeric["anvil_validation"])
        reseal_export_package(numeric)
        with self.assertRaisesRegex(
            ValueError,
            "Anvil validation report does not match package envelopes",
        ):
            validate_export_package(numeric)

    def test_export_validator_binds_candidate_code_to_envelope_projection(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            tampered = copy.deepcopy(service.card_plane_export()["export"])
        tampered["cards"][0]["candidate_code"] = "C01A"
        reseal_export_package(tampered)
        with self.assertRaisesRegex(
            ValueError,
            "package candidate code differs from envelope projection",
        ):
            validate_export_package(tampered)

        planned = [
            {
                "candidate_code": row["candidate_code"],
                "source_digest": row["source_digest"],
                "event": copy.deepcopy(row["event"]),
            }
            for row in tampered["cards"]
        ]
        planned[0]["candidate_code"] = "C01A"
        with self.assertRaisesRegex(
            ValueError,
            "package candidate code differs from envelope projection",
        ):
            build_export_package(planned, truth_state="local_unacknowledged")

    def test_export_validator_closes_membership_order_and_catalog_coverage(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            original = service.card_plane_export()["export"]

        mutations = []
        reordered = copy.deepcopy(original)
        reordered["cards"][0], reordered["cards"][1] = (
            reordered["cards"][1],
            reordered["cards"][0],
        )
        mutations.append(("order", reordered, "canonical candidate/Card order"))
        duplicate_code = copy.deepcopy(original)
        duplicate_code["cards"][1]["candidate_code"] = duplicate_code["cards"][0]["candidate_code"]
        mutations.append(("candidate_code", duplicate_code, "candidate codes must be unique"))
        duplicate_card = copy.deepcopy(original)
        duplicate_card["cards"][1]["card_id"] = duplicate_card["cards"][0]["card_id"]
        mutations.append(("card_id", duplicate_card, "Card identities must be unique"))
        duplicate_event = copy.deepcopy(original)
        duplicate_event["cards"][1]["event"]["event_id"] = duplicate_event["cards"][0]["event"]["event_id"]
        mutations.append(("event_id", duplicate_event, "event identities must be unique"))
        for name, tampered, message in mutations:
            with self.subTest(name=name):
                reseal_export_package(tampered)
                with self.assertRaisesRegex(ValueError, message):
                    validate_export_package(tampered)

        partial = copy.deepcopy(original)
        partial["cards"].pop()
        rebuild_package_views(partial)
        with self.assertRaisesRegex(
            ValueError,
            "does not cover the committed candidate catalog",
        ):
            validate_export_package(partial)

    def test_export_validator_binds_envelope_display_and_event_provenance(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            original = service.card_plane_export()["export"]

        envelope_mutations = (
            ("title", lambda envelope: envelope.__setitem__("title", "Forged title")),
            ("languages", lambda envelope: envelope["projections"].__setitem__("languages", ["en"])),
            ("teaching_truth", lambda envelope: envelope["projections"].__setitem__("teaching_truth", "accepted_for_teaching")),
            ("derived", lambda envelope: envelope["derived"].__setitem__("authority", "community_authority")),
            ("truth", lambda envelope: envelope["truth"].__setitem__("record_owner", "community-council")),
        )
        for name, mutate in envelope_mutations:
            with self.subTest(envelope=name):
                tampered = copy.deepcopy(original)
                mutate(tampered["cards"][0]["envelope"])
                reseal_member_event(tampered, 0, copy_row_envelope=True)
                with self.assertRaises(ValueError):
                    card_plane_contract.validate_card_event(
                        tampered["cards"][0]["event"]
                    )
                with self.assertRaises(ValueError):
                    validate_export_package(tampered)

        authority = copy.deepcopy(original)
        envelope = authority["cards"][0]["envelope"]
        envelope["content"]["authoritative"]["card"]["validation_facets"].append(
            "community_attested"
        )
        envelope["content"]["digest"] = digest(
            envelope["content"]["authoritative"]
        )
        reseal_member_event(authority, 0, copy_row_envelope=True)
        with self.assertRaisesRegex(ValueError, "cannot claim review"):
            validate_export_package(authority)

        event_provenance_mutations = (
            ("actor_id", lambda event: event["actor"].__setitem__("id", "other")),
            ("actor_type", lambda event: event["actor"].__setitem__("type", "agent")),
            ("visibility", lambda event: event.__setitem__("visibility", "public")),
            ("occurred_at", lambda event: event.__setitem__("occurred_at", "2026-07-15T00:00:00Z")),
            ("received_at", lambda event: event.__setitem__("received_at", "2026-07-15T00:00:00Z")),
            ("correlation", lambda event: event["causality"].__setitem__("correlation_id", "forged")),
        )
        for name, mutate in event_provenance_mutations:
            with self.subTest(event=name):
                tampered = copy.deepcopy(original)
                mutate(tampered["cards"][0]["event"])
                reseal_member_event(tampered, 0)
                with self.assertRaises(ValueError):
                    validate_export_package(tampered)

        split = copy.deepcopy(original)
        split["cards"][0]["envelope"]["revision"]["event_id"] = "row-only"
        split["cards"][0]["member_digest"] = digest(
            {
                "envelope": split["cards"][0]["envelope"],
                "event": split["cards"][0]["event"],
            }
        )
        rebuild_package_views(split)
        with self.assertRaisesRegex(ValueError, "delivered event envelope"):
            validate_export_package(split)

    def test_export_validator_binds_authoritative_content_to_committed_sources(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            original = service.card_plane_export()["export"]

        mutations = (
            (
                "teaching_truth",
                lambda authoritative: authoritative["card"].__setitem__(
                    "teaching_truth", "accepted_for_teaching"
                ),
            ),
            (
                "community_reviewed",
                lambda authoritative: authoritative["card"].__setitem__(
                    "community_reviewed", True
                ),
            ),
            (
                "community_attested",
                lambda authoritative: authoritative["claims"].__setitem__(
                    "community_attested", True
                ),
            ),
            (
                "fabricated_source",
                lambda authoritative: authoritative["sources"].append(
                    {"authority": "expert_verified"}
                ),
            ),
        )
        for name, mutate in mutations:
            with self.subTest(name=name):
                tampered = copy.deepcopy(original)
                row = tampered["cards"][-1]
                authoritative = row["envelope"]["content"]["authoritative"]
                mutate(authoritative)
                changed_digest = digest(authoritative)
                row["envelope"]["content"]["digest"] = changed_digest
                row["source_digest"] = changed_digest
                reseal_member_event(
                    tampered, len(tampered["cards"]) - 1, copy_row_envelope=True
                )
                rebuild_package_views(tampered)
                with self.assertRaisesRegex(
                    ValueError,
                    "differs from the committed candidate source catalog",
                ):
                    validate_export_package(tampered)

    def test_status_export_and_dry_run_do_not_create_card_plane_state(self):
        with tempfile.TemporaryDirectory() as state:
            service, _records = self.records(state)
            root = Path(state) / "card-plane"
            service.card_plane_status()
            self.assertFalse(root.exists())
            service.card_plane_export()
            self.assertFalse(root.exists())
            service.card_plane_stage({"dry_run": True}, "dry-run")
            self.assertFalse(root.exists())

    def test_stage_is_dedicated_immutable_local_outbox_and_stale_is_honest(self):
        with tempfile.TemporaryDirectory() as state:
            _service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            result = outbox.stage(records, idempotency_key="stage-1")
            self.assertEqual(result["staged"], 10)
            self.assertEqual(result["truth_state"], "local_unacknowledged")
            replay = outbox.stage(records, idempotency_key="stage-1")
            self.assertTrue(replay["idempotent"])
            changed = copy.deepcopy(records)
            changed[0]["card"]["intended_outcome"] += " Bounded source revision."
            self.assertEqual(outbox.status(changed)["truth_state"], "local_stale")
            plan = outbox.plan(changed)
            revised = next(row for row in plan if row["candidate_code"] == changed[0]["candidate_code"])
            self.assertEqual(revised["event"]["event_type"], "card.revised")
            self.assertEqual(revised["event"]["revision"]["resulting"], 2)
            database = Path(state) / "card-plane" / "outbox.sqlite3"
            self.assertTrue(database.is_file())

    def test_existing_spool_preflight_rejects_foreign_future_hardlink_and_mode_unchanged(self):
        mutations = ("future", "schema", "mode")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as state:
                _service, records = self.records(state)
                outbox = CardPlaneOutbox(Path(state))
                outbox.stage(records, idempotency_key="stage")
                database = Path(state) / "card-plane" / "outbox.sqlite3"
                if mutation == "future":
                    connection = sqlite3.connect(str(database))
                    try:
                        connection.execute("PRAGMA user_version=999")
                        connection.commit()
                    finally:
                        connection.close()
                elif mutation == "schema":
                    connection = sqlite3.connect(str(database))
                    try:
                        connection.execute("DROP TRIGGER card_outbox_no_update")
                        connection.execute(
                            "CREATE TRIGGER card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN SELECT 1; END"
                        )
                        connection.commit()
                    finally:
                        connection.close()
                else:
                    os.chmod(database, 0o640)
                before = (database.read_bytes(), database.stat().st_mode)
                with self.assertRaises(CardPlaneOutboxError):
                    CardPlaneOutbox(Path(state))
                self.assertEqual(
                    (database.read_bytes(), database.stat().st_mode), before
                )

        with tempfile.TemporaryDirectory() as state, tempfile.TemporaryDirectory() as outside:
            _service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            database = Path(state) / "card-plane" / "outbox.sqlite3"
            alias = Path(outside) / "hardlink.sqlite3"
            os.link(database, alias)
            before = alias.read_bytes()
            with self.assertRaises(CardPlaneOutboxError):
                CardPlaneOutbox(Path(state))
            self.assertEqual(alias.read_bytes(), before)

    def test_only_exact_durable_postgres_receipts_acknowledge(self):
        with tempfile.TemporaryDirectory() as state:
            _service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            event = outbox.plan(records)[0]["event"]
            invalid = accepted_receipt(event)
            invalid["durable"] = False
            with self.assertRaises(CardPlaneOutboxError):
                outbox.acknowledge(invalid, idempotency_key="bad-durable")
            self.assertEqual(outbox.status(records)["truth_state"], "local_unacknowledged")
            self.assertEqual(outbox.status(records)["quarantine_count"], 1)

            wrong = accepted_receipt(event)
            wrong["event_digest"] = "sha256:" + "0" * 64
            with self.assertRaises(CardPlaneOutboxError):
                outbox.acknowledge(wrong, idempotency_key="bad-binding")
            self.assertEqual(outbox.status(records)["quarantine_count"], 2)

            boolean_numbers = accepted_receipt(event)
            boolean_numbers["revision"] = True
            boolean_numbers["origin_ack"]["sequence"] = True
            boolean_numbers["overwind_watermark"] = True
            with self.assertRaises(CardPlaneOutboxError):
                outbox.acknowledge(
                    boolean_numbers, idempotency_key="bad-boolean-numbers"
                )
            self.assertEqual(outbox.status(records)["quarantine_count"], 3)

            result = outbox.acknowledge(
                accepted_receipt(event), idempotency_key="good-accepted"
            )
            self.assertEqual(result["truth_state"], "acknowledged")
            status = outbox.status(records)
            self.assertEqual(status["counts"]["acknowledged"], 1)
            self.assertEqual(status["truth_state"], "local_unacknowledged")

    def test_huge_receipt_positions_are_rejected_and_quarantined_before_sqlite(self):
        with tempfile.TemporaryDirectory() as state:
            _service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            event = outbox.plan(records)[0]["event"]
            receipt = accepted_receipt(event, position=9223372036854775808)
            with self.assertRaisesRegex(
                CardPlaneOutboxError,
                "receipt ledger position is invalid",
            ):
                outbox.acknowledge(receipt, idempotency_key="huge-position")
            status = outbox.status(records)
            self.assertEqual(status["receipt_count"], 0)
            self.assertEqual(status["quarantine_count"], 1)

    def test_rejected_receipt_replays_once_and_key_conflicts_fail_without_new_quarantine(self):
        with tempfile.TemporaryDirectory() as state:
            _service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            event = outbox.plan(records)[0]["event"]
            invalid = accepted_receipt(event)
            invalid["durable"] = False
            for _attempt in range(2):
                with self.assertRaises(CardPlaneOutboxError):
                    outbox.acknowledge(invalid, idempotency_key="stable-rejection")
            self.assertEqual(outbox.status(records)["quarantine_count"], 1)
            different = accepted_receipt(event)
            different["authoritative_backend"] = "sqlite"
            with self.assertRaisesRegex(CardPlaneOutboxError, "conflicts"):
                outbox.acknowledge(
                    different, idempotency_key="stable-rejection"
                )
            self.assertEqual(outbox.status(records)["quarantine_count"], 1)

    def test_exact_idempotent_duplicate_receipt_is_a_durable_ack(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            event = outbox.plan(records)[0]["event"]
            preview = service.card_plane_acknowledge(
                {"receipt": duplicate_receipt(event), "dry_run": True},
                "acknowledge-dry-run",
            )
            self.assertTrue(preview["dry_run"])
            self.assertFalse(preview["live_mutation"])
            self.assertEqual(outbox.status(records)["receipt_count"], 0)
            result = outbox.acknowledge(
                duplicate_receipt(event), idempotency_key="good-duplicate"
            )
            self.assertEqual(result["truth_state"], "acknowledged")
            extra = duplicate_receipt(outbox.plan(records)[1]["event"], 2)
            extra["origin_ack"] = {"node": ORIGIN_NODE, "sequence": 2}
            with self.assertRaises(CardPlaneOutboxError):
                outbox.acknowledge(extra, idempotency_key="duplicate-extra-field")

    def test_backup_restore_and_rollback_include_the_durable_card_plane_spool(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            event = outbox.plan(records)[0]["event"]
            outbox.acknowledge(
                accepted_receipt(event), idempotency_key="acknowledge"
            )
            backup = service.backup_manager.create()
            bundle = Path(backup["path"])
            self.assertTrue((bundle / "card-plane.sqlite3").is_file())
            verified = service.backup_manager.verify(bundle)
            self.assertTrue(verified["ok"], verified["errors"])
            self.assertEqual(
                verified["chain_audit"]["card_plane"]["receipts_checked"], 1
            )
            shutil.rmtree(Path(state) / "card-plane")
            receipt = service.backup_manager.restore(bundle)
            restored = CardPlaneOutbox(Path(state)).status(records)
            self.assertEqual(restored["event_count"], 10)
            self.assertEqual(restored["receipt_count"], 1)
            rollback = Path(receipt["rollback_backup"])
            self.assertTrue((rollback / "card-plane.sqlite3").is_file())

    def test_backup_before_staging_verifies_and_restores_without_inventing_spool_state(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            card_plane_root = Path(state) / "card-plane"
            self.assertFalse(card_plane_root.exists())
            backup = service.backup_manager.create()
            verified = service.backup_manager.verify(backup["path"])
            self.assertTrue(verified["ok"], verified["errors"])
            self.assertEqual(
                verified["chain_audit"]["card_plane"]["events_checked"], 0
            )
            restored = service.backup_manager.restore(backup["path"])
            self.assertEqual(
                restored["migration_audit"]["card_plane"]["restore_selection"],
                "preserve_live_superset",
            )
            self.assertFalse(card_plane_root.exists())
            self.assertEqual(service.card_plane_status()["event_count"], 0)
            self.assertEqual(len(records), 10)

    def test_backup_creation_aborts_before_publish_when_card_plane_audit_fails(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            CardPlaneOutbox(Path(state)).stage(records, idempotency_key="stage")
            live = Path(state) / "card-plane" / "outbox.sqlite3"
            connection = sqlite3.connect(str(live))
            try:
                connection.execute("DROP TRIGGER card_outbox_no_update")
                connection.execute(
                    "CREATE TRIGGER card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN SELECT 1; END"
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(BackupError, "failed preflight"):
                service.backup_manager.create()
            published = list((Path(state) / "backups").glob("backup-*"))
            self.assertEqual(published, [])

    def test_restore_failures_after_core_or_card_plane_install_roll_back_both_roots(self):
        for failure_target in ("database", "card-plane"):
            with self.subTest(failure_target=failure_target), tempfile.TemporaryDirectory() as target_state:
                target, target_records = self.records(target_state)
                target_outbox = CardPlaneOutbox(Path(target_state))
                target_outbox.stage(target_records, idempotency_key="target-stage")
                database_root = target.storage.database_root
                card_plane_root = Path(target_state) / "card-plane"
                live_card_plane = card_plane_root / "outbox.sqlite3"
                older_card_plane = Path(target_state) / "older-card-plane.sqlite3"
                shutil.copy2(live_card_plane, older_card_plane)
                revised = copy.deepcopy(target_records)
                revised[0]["card"]["intended_outcome"] += " Source revision."
                target_outbox.stage(revised, idempotency_key="target-revise")
                backup = target.backup_manager.create()
                os.replace(older_card_plane, live_card_plane)
                before_database_inode = database_root.stat().st_ino
                before_card_plane_inode = card_plane_root.stat().st_ino
                before_events = {
                    partition: target.storage.events(partition)
                    for partition in ("private", "public")
                }
                before_card_status = target_outbox.status(target_records)
                real_replace = os.replace

                def replace_then_fail(source_path, destination_path):
                    source_text = str(source_path)
                    destination_text = str(destination_path)
                    should_fail = (
                        ".restore-stage-" in source_text
                        and Path(source_text).name == failure_target
                        and Path(destination_text).name == failure_target
                    )
                    real_replace(source_path, destination_path)
                    if should_fail:
                        raise OSError("synthetic restore publication failure")

                with mock.patch(
                    "hapa_language.backup.os.replace",
                    side_effect=replace_then_fail,
                ):
                    with self.assertRaisesRegex(
                        OSError, "synthetic restore publication failure"
                    ):
                        target.backup_manager.restore(backup["path"])

                self.assertEqual(database_root.stat().st_ino, before_database_inode)
                self.assertEqual(card_plane_root.stat().st_ino, before_card_plane_inode)
                self.assertEqual(
                    {
                        partition: target.storage.events(partition)
                        for partition in ("private", "public")
                    },
                    before_events,
                )
                self.assertEqual(
                    CardPlaneOutbox(Path(target_state)).status(target_records),
                    before_card_status,
                )

    def test_restore_never_regresses_a_newer_live_durable_receipt(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            backup = service.backup_manager.create()
            event = outbox.plan(records)[0]["event"]
            outbox.acknowledge(
                accepted_receipt(event), idempotency_key="newer-live-ack"
            )
            self.assertEqual(outbox.status(records)["receipt_count"], 1)
            receipt = service.backup_manager.restore(backup["path"])
            restored = CardPlaneOutbox(Path(state)).status(records)
            self.assertEqual(restored["receipt_count"], 1)
            self.assertEqual(restored["counts"]["acknowledged"], 1)
            self.assertEqual(
                receipt["migration_audit"]["card_plane"]["restore_selection"],
                "preserve_live_superset",
            )

    def test_restore_comparison_sees_newer_receipt_committed_only_in_live_wal(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            backup = service.backup_manager.create()
            event = outbox.plan(records)[0]["event"]
            receipt_value = accepted_receipt(event)
            live = Path(state) / "card-plane" / "outbox.sqlite3"
            writer = sqlite3.connect(str(live))
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute(
                    "INSERT INTO card_receipts(receipt_id,event_id,card_id,revision,ledger_position,receipt_digest,receipt_json,acknowledged_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        receipt_value["receipt_id"],
                        event["event_id"],
                        event["card_id"],
                        event["revision"]["resulting"],
                        1,
                        digest(receipt_value),
                        canonical_json(receipt_value),
                        "2026-07-15T00:00:00Z",
                    ),
                )
                writer.commit()
                self.assertGreater((live.with_name(live.name + "-wal")).stat().st_size, 0)
                restore = service.backup_manager.restore(backup["path"])
            finally:
                writer.close()
            self.assertEqual(
                restore["migration_audit"]["card_plane"]["restore_selection"],
                "preserve_live_superset",
            )
            self.assertEqual(CardPlaneOutbox(Path(state)).status(records)["receipt_count"], 1)

    def test_restore_fails_before_swap_on_divergent_immutable_history(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            backup = service.backup_manager.create()
            live = Path(state) / "card-plane" / "outbox.sqlite3"
            connection = sqlite3.connect(str(live))
            try:
                connection.execute("DROP TRIGGER card_outbox_no_update")
                connection.execute(
                    "UPDATE card_outbox SET staged_at=? WHERE origin_sequence=1",
                    ("2099-01-01T00:00:00Z",),
                )
                connection.execute(
                    "CREATE TRIGGER card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN SELECT RAISE(ABORT, 'Card-plane events are immutable'); END"
                )
                connection.commit()
            finally:
                connection.close()
            database_inode = (Path(state) / "database").stat().st_ino
            with self.assertRaises(BackupError):
                service.backup_manager.restore(backup["path"])
            self.assertEqual((Path(state) / "database").stat().st_ino, database_inode)
            connection = sqlite3.connect(str(live))
            try:
                self.assertEqual(
                    connection.execute(
                        "SELECT staged_at FROM card_outbox WHERE origin_sequence=1"
                    ).fetchone()[0],
                    "2099-01-01T00:00:00Z",
                )
            finally:
                connection.close()

    def test_backup_captures_a_quiescent_wal_source_and_v1_is_truthfully_rejected(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            live = Path(state) / "card-plane" / "outbox.sqlite3"
            writer = sqlite3.connect(str(live))
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute(
                    "INSERT INTO receipt_quarantine(quarantine_id,event_id,reason,receipt_json,recorded_at) VALUES(?,?,?,?,?)",
                    ("wal-fixture", None, "fixture", "{}", "2026-07-15T00:00:00Z"),
                )
                writer.commit()
                backup = service.backup_manager.create()
            finally:
                writer.close()
            verified = service.backup_manager.verify(backup["path"])
            self.assertTrue(verified["ok"], verified["errors"])
            self.assertEqual(
                verified["chain_audit"]["card_plane"]["quarantine_count"], 1
            )

            legacy = Path(state) / "legacy-v1-shape"
            shutil.copytree(backup["path"], legacy)
            (legacy / "card-plane.sqlite3").unlink()
            rejected = service.backup_manager.verify(legacy)
            self.assertFalse(rejected["ok"])
            self.assertEqual(
                rejected["errors"][0]["error"],
                "legacy_backup_v1_not_supported",
            )

    def test_backup_verification_reports_malformed_card_plane_json_without_raising(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            CardPlaneOutbox(Path(state)).stage(records, idempotency_key="stage")
            backup = service.backup_manager.create()
            bundle = Path(backup["path"])
            database = bundle / "card-plane.sqlite3"
            connection = sqlite3.connect(str(database))
            try:
                connection.execute("DROP TRIGGER card_outbox_no_update")
                original = connection.execute(
                    "SELECT event_json FROM card_outbox ORDER BY origin_sequence LIMIT 1"
                ).fetchone()[0]
                malformed = '{"schema":"duplicate-root",' + original[1:]
                connection.execute(
                    "UPDATE card_outbox SET event_json=? WHERE origin_sequence=1",
                    (malformed,),
                )
                connection.commit()
            finally:
                connection.close()

            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            encoded_database = database.read_bytes()
            manifest["databases"]["card_plane"]["sha256"] = hashlib.sha256(
                encoded_database
            ).hexdigest()
            manifest["databases"]["card_plane"]["byte_length"] = len(
                encoded_database
            )
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            manifest_path.write_bytes(manifest_bytes)
            (bundle / "manifest.sha256").write_text(
                hashlib.sha256(manifest_bytes).hexdigest() + "\n",
                encoding="ascii",
            )

            verified = service.backup_manager.verify(bundle)
            self.assertFalse(verified["ok"])
            details = next(
                item["details"]
                for item in verified["errors"]
                if item.get("partition") == "card_plane"
                and item.get("error") == "database_chain_invalid"
            )
            self.assertTrue(
                any(item["error"] == "card_plane_event_invalid" for item in details)
            )

    def test_backup_verification_rejects_a_rehashed_but_causally_severed_revision(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            outbox = CardPlaneOutbox(Path(state))
            outbox.stage(records, idempotency_key="stage")
            changed = copy.deepcopy(records)
            changed[0]["card"]["intended_outcome"] += " Bounded revision."
            outbox.stage(changed, idempotency_key="revise")
            backup = service.backup_manager.create()
            bundle = Path(backup["path"])
            database = bundle / "card-plane.sqlite3"

            connection = sqlite3.connect(str(database))
            try:
                connection.execute("DROP TRIGGER card_outbox_no_update")
                row = connection.execute(
                    "SELECT event_id,event_json FROM card_outbox ORDER BY origin_sequence DESC LIMIT 1"
                ).fetchone()
                unrelated_event_id = connection.execute(
                    "SELECT event_id FROM card_outbox WHERE origin_sequence=2"
                ).fetchone()[0]
                event = json.loads(row[1])
                event["causality"]["causation_id"] = unrelated_event_id
                digest_input = copy.deepcopy(event)
                digest_input["digests"].pop("event")
                event["digests"]["event"] = digest(digest_input)
                connection.execute(
                    "UPDATE card_outbox SET event_digest=?,event_json=? WHERE event_id=?",
                    (event["digests"]["event"], canonical_json(event), row[0]),
                )
                connection.execute(
                    "CREATE TRIGGER card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN SELECT RAISE(ABORT, 'Card-plane events are immutable'); END"
                )
                connection.commit()
            finally:
                connection.close()

            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            encoded_database = database.read_bytes()
            manifest["databases"]["card_plane"]["sha256"] = hashlib.sha256(
                encoded_database
            ).hexdigest()
            manifest["databases"]["card_plane"]["byte_length"] = len(
                encoded_database
            )
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            manifest_path.write_bytes(manifest_bytes)
            (bundle / "manifest.sha256").write_text(
                hashlib.sha256(manifest_bytes).hexdigest() + "\n",
                encoding="ascii",
            )

            verified = service.backup_manager.verify(bundle)
            self.assertFalse(verified["ok"])
            details = next(
                item["details"]
                for item in verified["errors"]
                if item.get("partition") == "card_plane"
                and item.get("error") == "database_chain_invalid"
            )
            self.assertTrue(
                any(
                    item["error"] == "card_plane_causal_chain_invalid"
                    for item in details
                ),
                details,
            )

    def test_backup_verification_rejects_foreign_schema_and_noop_immutability_trigger(self):
        with tempfile.TemporaryDirectory() as state:
            service, records = self.records(state)
            CardPlaneOutbox(Path(state)).stage(records, idempotency_key="stage")
            backup = service.backup_manager.create()
            bundle = Path(backup["path"])
            database = bundle / "card-plane.sqlite3"

            connection = sqlite3.connect(str(database))
            try:
                connection.execute("DROP TRIGGER card_outbox_no_update")
                connection.execute(
                    "CREATE TRIGGER card_outbox_no_update BEFORE UPDATE ON card_outbox BEGIN SELECT 1; END"
                )
                connection.execute("PRAGMA application_id=123456")
                connection.execute("PRAGMA user_version=999")
                connection.commit()
            finally:
                connection.close()

            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            encoded_database = database.read_bytes()
            manifest["databases"]["card_plane"]["sha256"] = hashlib.sha256(
                encoded_database
            ).hexdigest()
            manifest["databases"]["card_plane"]["byte_length"] = len(
                encoded_database
            )
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            manifest_path.write_bytes(manifest_bytes)
            (bundle / "manifest.sha256").write_text(
                hashlib.sha256(manifest_bytes).hexdigest() + "\n",
                encoding="ascii",
            )

            verified = service.backup_manager.verify(bundle)
            self.assertFalse(verified["ok"])
            details = next(
                item["details"]
                for item in verified["errors"]
                if item.get("partition") == "card_plane"
                and item.get("error") == "database_chain_invalid"
            )
            error_codes = {item["error"] for item in details}
            self.assertIn("card_plane_application_id_invalid", error_codes)
            self.assertIn("card_plane_schema_version_invalid", error_codes)
            self.assertIn("card_plane_schema_fingerprint_invalid", error_codes)

    def test_browser_surface_labels_local_staging_and_offline_download_honestly(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Stage locally — never send", html)
        self.assertIn("not delivery, sync, or acknowledgement", script)
        self.assertIn('cardPlaneStatus: "/v1/card-plane/status"', script)
        self.assertIn(
            'cardPlaneDeliveryEligibility: "/v1/card-plane/delivery-eligibility"',
            script,
        )
        self.assertIn('cardPlaneExport: "/v1/card-plane/export"', script)
        self.assertIn('cardPlaneStage: "/v1/card-plane/stage"', script)
        self.assertIn('advertisedRoute("GET", ROUTES.cardPlaneStatus)', script)
        self.assertIn(
            'advertisedRoute("GET", ROUTES.cardPlaneDeliveryEligibility)',
            script,
        )
        self.assertIn('advertisedRoute("GET", ROUTES.cardPlaneExport)', script)
        self.assertIn('id="card-plane-delivery-state"', html)
        self.assertIn('id="card-plane-eligible-events"', html)
        self.assertNotIn('id="card-plane-deliver"', html)
        eligibility = script.split(
            "function renderCardPlaneDeliveryEligibility", 1
        )[1].split("async function stageCardPlane", 1)[0]
        self.assertIn("Blocked — reviewer approval required", eligibility)
        self.assertIn("Network not attempted · token not loaded · outbox unchanged", eligibility)
        self.assertNotIn('method: "POST"', eligibility)

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript syntax verification")
    def test_card_plane_browser_delivery_gate_keeps_valid_javascript(self):
        result = subprocess.run(
            ["node", "--check", str(ROOT / "web" / "app.js")],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_card_plane_modules_have_no_network_or_process_path(self):
        forbidden = {
            "asyncio", "http", "requests", "socket", "subprocess", "urllib",
        }
        for name in ("card_plane.py", "card_plane_outbox.py"):
            tree = ast.parse((ROOT / "hapa_language" / name).read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, {"Popen", "run", "system", "urlopen"})
            self.assertTrue(imported.isdisjoint(forbidden), (name, imported & forbidden))


if __name__ == "__main__":
    unittest.main()
