import hashlib
import http.client
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import patch

from hapa_language import wiktionary_acquisition as acquisition_module
from hapa_language.api import create_server
from hapa_language.capacity_reservations import (
    CapacityReservationCoordinator,
    CapacityReservationError,
)
from hapa_language.cli import main
from hapa_language.events import canonical_json
from hapa_language.service import HapaLanguageService, ROUTE_INVENTORY
from hapa_language.wiktionary_acquisition import (
    CAPACITY_SCHEMA,
    EXPECTED_MEMBER_COUNT,
    EXPECTED_METADATA_TOTAL_BYTES,
    EXPECTED_TOTAL_BYTES,
    EXPECTED_XML_TOTAL_BYTES,
    FIXTURE_COHORT_RECEIPT_SCHEMA,
    LOCK_SHA256,
    SOURCE_LOCK_ID,
    SOURCE_LOCK_SCHEMA,
    WiktionaryAcquirer,
    WiktionaryAcquisitionError,
    WiktionaryStreamingVault,
)
from hapa_language.wiktionary_acquisition_jobs import (
    DEEP_EVIDENCE_REJECTED_STATUS,
    DEEP_EVIDENCE_REJECTED_TRUTH,
    DEEP_TRUTH_STATE,
    DEEP_VERIFICATION_METHOD,
    DEEP_VERIFICATION_SCHEMA,
    NETWORK_EXACT_WIKIMEDIA,
    JobStepResult,
    WiktionaryAcquisitionJobBackend,
    WiktionaryAcquisitionJobError,
    WiktionaryAcquisitionJobManager,
    _digest,
    _production_vault_identity,
    _safe_result,
)
from tests.test_wiktionary_acquisition import FixtureTransport, fixture_specs


ROOT = Path(__file__).resolve().parents[1]


def capacity(now, *, stale=False, ok=True):
    measured = now - timedelta(minutes=10) if stale else now - timedelta(seconds=1)
    basis = {
        "schema": CAPACITY_SCHEMA,
        "append_only_observation": True,
        "measured_at": measured.isoformat(timespec="milliseconds").replace(
            "+00:00", "Z"
        ),
        "expires_at": (measured + timedelta(seconds=300)).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z"),
        "ok": ok,
        "result": "capacity_ready_for_attempt_only" if ok else "capacity_blocked",
    }
    return {
        **basis,
        "receipt_sha256": hashlib.sha256(
            canonical_json(basis).encode("utf-8")
        ).hexdigest(),
    }


class FakeBackend:
    def __init__(self, clock, *, stale=False, done=True):
        self.clock = clock
        self.stale = stale
        self.done = done
        self.executions = []

    def preflight(self, operation):
        return capacity(self.clock(), stale=self.stale)

    def execute(self, operation, *, network_authority, checkpoint):
        self.executions.append((operation, network_authority, dict(checkpoint)))
        return JobStepResult(
            self.done,
            {
                "phase": operation,
                "basis_points": 10_000 if self.done else 5_000,
                "member_index": 1,
                "completed_members": 1,
                "total_members": 6,
                "current_language": "en",
                "current_member_id": "wiktionary:en:20260701:pages-articles",
            },
            {
                "operation": operation,
                "status": "complete" if self.done else "partial",
                "network_used": operation == "acquire",
                "activation_performed": False,
                "queryable": False,
                "extraction_performed": False,
                "backup_verified": False,
                "promotion_allowed": False,
                "accepted_for_teaching": False,
            },
        )


class BlockingBackend(FakeBackend):
    def __init__(self, clock):
        super().__init__(clock, done=False)
        self.started = threading.Event()
        self.release = threading.Event()

    def execute(self, operation, *, network_authority, checkpoint):
        self.started.set()
        self.release.wait(5)
        return super().execute(
            operation,
            network_authority=network_authority,
            checkpoint=checkpoint,
        )


class WiktionaryFixtureBackendBoundaryTests(unittest.TestCase):
    """Exercise real vault mechanics without presenting fixtures as production."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.specs, self.data = fixture_specs()
        self.vault = WiktionaryStreamingVault(
            self.state, self.specs, chunk_bytes=7, create=True
        )
        self.transport = FixtureTransport(self.data)
        self.acquirer = WiktionaryAcquirer.__new__(WiktionaryAcquirer)
        self.acquirer.bundle = {}
        self.acquirer.source_lock = {
            "manifest_sha256": self.vault.source_lock_sha256
        }
        self.acquirer.toolchain_lock = {
            "execution_eligible": False,
            "wheel_lock": {},
            "runtime": {},
            "debts": [],
        }
        self.acquirer.specs = self.specs
        self.acquirer.vault = self.vault
        self.acquirer._transport = lambda allow_network: self.transport
        self.backend = WiktionaryAcquisitionJobBackend(
            self.state,
            acquire_step_bytes=1024,
            acquirer_factory=lambda _state_root, *, create: self.acquirer,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _acquire_members(self):
        for index in range(len(self.specs)):
            step = self.backend.execute(
                "acquire",
                network_authority=NETWORK_EXACT_WIKIMEDIA,
                checkpoint={"member_index": index},
            )
            self.assertFalse(step.done)
            self.assertEqual(step.progress["member_index"], index + 1)

    def _closure_step(self):
        return self.backend.execute(
            "acquire",
            network_authority=NETWORK_EXACT_WIKIMEDIA,
            checkpoint={"member_index": len(self.specs)},
        )

    def _xml_object(self):
        spec = self.specs[2]
        receipt = self.vault.verified_member(spec, deep=True)
        self.assertIsNotNone(receipt)
        return self.vault.object_path(receipt["local_sha256"])

    def _flip_same_length_byte(self, path):
        before = path.stat().st_size
        with path.open("r+b") as stream:
            first = stream.read(1)
            self.assertTrue(first)
            stream.seek(0)
            stream.write(bytes([first[0] ^ 1]))
            stream.flush()
            os.fsync(stream.fileno())
        self.assertEqual(path.stat().st_size, before)

    def test_fixture_cohort_is_explicit_and_production_backend_refuses_completion(self):
        self._acquire_members()
        with self.assertRaises(WiktionaryAcquisitionError) as rejected:
            self._closure_step()
        self.assertEqual(rejected.exception.code, "deep_verification_evidence_invalid")

        fixture_receipt = self.vault.verified_cohort(deep=True)
        self.assertIsNotNone(fixture_receipt)
        self.assertEqual(fixture_receipt["schema"], FIXTURE_COHORT_RECEIPT_SCHEMA)
        self.assertTrue(fixture_receipt["synthetic"])
        self.assertNotEqual(fixture_receipt["source_lock_sha256"], LOCK_SHA256)

        ordinary = self.acquirer.status()
        self.assertTrue(ordinary["cohort_receipt_present"])
        self.assertFalse(ordinary["cohort_sealed"])
        with self.assertRaises(WiktionaryAcquisitionError) as verify_rejected:
            self.backend.execute("verify", network_authority="none", checkpoint={})
        self.assertEqual(
            verify_rejected.exception.code, "deep_verification_evidence_invalid"
        )

    def test_fixture_execution_rejects_pre_inventory_same_length_tamper(self):
        self._acquire_members()
        target = self._xml_object()
        original = self.vault._seal_inventory_unlocked

        def tamper_before_inventory():
            self._flip_same_length_byte(target)
            return original()

        self.vault._seal_inventory_unlocked = tamper_before_inventory
        with self.assertRaises(WiktionaryAcquisitionError) as caught:
            self._closure_step()
        self.assertEqual(caught.exception.code, "object_integrity_failed")
        self.assertFalse(self.vault.inventory_path().exists())
        self.assertFalse(self.vault.cohort_receipt_path().exists())

    def test_fixture_execution_rolls_back_publication_boundary_tamper(self):
        self._acquire_members()
        target = self._xml_object()
        cohort_path = self.vault.cohort_receipt_path()
        original_write = acquisition_module._write_json_exclusive

        def tamper_after_publication(path, value):
            identity = original_write(path, value)
            if Path(path) == cohort_path:
                self._flip_same_length_byte(target)
            return identity

        with patch.object(
            acquisition_module,
            "_write_json_exclusive",
            side_effect=tamper_after_publication,
        ):
            with self.assertRaises(WiktionaryAcquisitionError) as caught:
                self._closure_step()
        self.assertEqual(caught.exception.code, "object_integrity_failed")
        self.assertFalse(self.vault.inventory_path().exists())
        self.assertFalse(cohort_path.exists())


class WiktionaryDeepEvidenceBoundaryTests(unittest.TestCase):
    """The result fixture below is only an untrusted contract-shaped input."""

    @staticmethod
    def _untrusted_contract_shape():
        identity = _production_vault_identity()
        blockers = ["production_fixture_contract_shape_not_runtime_evidence"]
        evidence = {
            "schema": DEEP_VERIFICATION_SCHEMA,
            "verification_method": DEEP_VERIFICATION_METHOD,
            "evidence_class": "production_custody",
            **{
                key: identity[key]
                for key in (
                    "source_lock_id",
                    "source_lock_schema",
                    "source_lock_sha256",
                    "synthetic",
                    "member_receipt_schema",
                    "relation_receipt_schema",
                    "inventory_schema",
                    "cohort_receipt_schema",
                    "vault_namespace",
                    "snapshot_date",
                    "expected_members",
                    "expected_relations",
                    "expected_metadata_bytes",
                    "expected_xml_bytes",
                    "expected_total_bytes",
                )
            },
            "vault_identity_sha256": _digest(identity),
            "cohort_member_count": EXPECTED_MEMBER_COUNT,
            "cohort_relation_count": 6,
            "cohort_expected_total_bytes": EXPECTED_TOTAL_BYTES,
            "cohort_observed_total_bytes": EXPECTED_TOTAL_BYTES,
            "cohort_receipt_sha256": "1" * 64,
            "inventory_sha256": "2" * 64,
            "relation_receipt_sha256s": [str(index) * 64 for index in range(3, 9)],
            "verified_members": EXPECTED_MEMBER_COUNT,
            "verified_relations": 6,
            "readiness_sha256": "9" * 64,
            "readiness_blockers": blockers,
            "current_content_rehashed": True,
            "publisher_metadata_revalidated": True,
            "xml_streams_reparsed": True,
            "publication_receipt_revalidated": True,
        }
        evidence["evidence_sha256"] = _digest(evidence)
        return {
            "operation": "verify",
            "status": "complete",
            "snapshot_date": "20260701",
            "source_lock_id": SOURCE_LOCK_ID,
            "source_lock_schema": SOURCE_LOCK_SCHEMA,
            "source_lock_sha256": LOCK_SHA256,
            "synthetic": False,
            "expected_members": EXPECTED_MEMBER_COUNT,
            "expected_relations": 6,
            "expected_metadata_bytes": EXPECTED_METADATA_TOTAL_BYTES,
            "expected_xml_bytes": EXPECTED_XML_TOTAL_BYTES,
            "expected_total_bytes": EXPECTED_TOTAL_BYTES,
            "verified_members": EXPECTED_MEMBER_COUNT,
            "verified_relations": 6,
            "partial_members": 0,
            "quarantined_members": 0,
            "missing_members": 0,
            "downloaded_bytes_lower_bound": EXPECTED_TOTAL_BYTES,
            "cohort_sealed": True,
            "cohort_receipt_sha256": evidence["cohort_receipt_sha256"],
            "inventory_sha256": evidence["inventory_sha256"],
            "readiness_sha256": evidence["readiness_sha256"],
            "readiness_blockers": blockers,
            "deep_verification_performed": True,
            "deep_verification": evidence,
            "truth_state": DEEP_TRUTH_STATE,
            "network_used": False,
            "activation_performed": False,
            "queryable": False,
            "extraction_performed": False,
            "backup_verified": False,
            "promotion_allowed": False,
            "accepted_for_teaching": False,
        }

    def assert_atomic_downgrade(self, candidate):
        selected = _safe_result(candidate)
        self.assertEqual(selected["status"], DEEP_EVIDENCE_REJECTED_STATUS)
        self.assertEqual(selected["truth_state"], DEEP_EVIDENCE_REJECTED_TRUTH)
        self.assertEqual(selected["verified_members"], 0)
        self.assertEqual(selected["verified_relations"], 0)
        self.assertFalse(selected["cohort_sealed"])
        for key in (
            "deep_verification_performed",
            "deep_verification",
            "cohort_receipt_sha256",
            "inventory_sha256",
            "readiness_sha256",
            "readiness_blockers",
            "partial_members",
            "quarantined_members",
            "missing_members",
            "downloaded_bytes_lower_bound",
        ):
            self.assertNotIn(key, selected)

    def test_fixture_identity_cannot_enter_production_deep_bundle(self):
        candidate = self._untrusted_contract_shape()
        evidence = candidate["deep_verification"]
        evidence["source_lock_id"] = "fixture-lock:wiktionary:core-six:synthetic-v1"
        evidence["synthetic"] = True
        evidence["cohort_receipt_schema"] = FIXTURE_COHORT_RECEIPT_SCHEMA
        evidence["evidence_sha256"] = _digest(
            {key: value for key, value in evidence.items() if key != "evidence_sha256"}
        )
        self.assert_atomic_downgrade(candidate)

    def test_every_tampered_deep_field_downgrades_the_whole_bundle(self):
        mutations = {
            "source_lock_sha256": "a" * 64,
            "source_lock_schema": "fixture.source-lock.v1",
            "synthetic": True,
            "cohort_receipt_schema": FIXTURE_COHORT_RECEIPT_SCHEMA,
            "cohort_member_count": 17,
            "cohort_relation_count": 5,
            "cohort_expected_total_bytes": EXPECTED_TOTAL_BYTES - 1,
            "vault_identity_sha256": "b" * 64,
            "cohort_receipt_sha256": "c" * 64,
            "inventory_sha256": "d" * 64,
            "readiness_sha256": "e" * 64,
        }
        for field, replacement in mutations.items():
            with self.subTest(field=field):
                candidate = self._untrusted_contract_shape()
                evidence = candidate["deep_verification"]
                evidence[field] = replacement
                evidence["evidence_sha256"] = _digest(
                    {
                        key: value
                        for key, value in evidence.items()
                        if key != "evidence_sha256"
                    }
                )
                self.assert_atomic_downgrade(candidate)

        candidate = self._untrusted_contract_shape()
        candidate["deep_verification"]["evidence_sha256"] = "f" * 64
        self.assert_atomic_downgrade(candidate)

        candidate = self._untrusted_contract_shape()
        candidate["cohort_receipt_sha256"] = "0" * 64
        self.assert_atomic_downgrade(candidate)


class WiktionaryAcquisitionJobLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.now = [datetime(2026, 7, 17, 5, 0, tzinfo=timezone.utc)]
        self.clock = lambda: self.now[0]

    def tearDown(self):
        self.temporary.cleanup()

    def test_capacity_adapter_preserves_nested_body_and_close_evidence(self):
        class NestedFailureLease:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                combined = CapacityReservationError(
                    "capacity_reservation_close_failed_after_operation",
                    "fixture nested body and close failure",
                )
                combined.original_error_code = getattr(
                    exc, "code", type(exc).__name__
                )
                combined.cleanup_evidence = {
                    "status": "failed",
                    "cleanup_error": "capacity_ledger_write_failed",
                }
                raise combined from exc

        state = self.state / "nested-capacity-adapter"
        state.mkdir()
        backend = WiktionaryAcquisitionJobBackend(
            state, capacity_registry_root=self.state / "nested-capacity-control"
        )
        with mock.patch.object(
            backend, "_reserve_acquisition", return_value=NestedFailureLease()
        ), mock.patch.object(
            backend,
            "_acquire_reserved",
            side_effect=WiktionaryAcquisitionError(
                "fixture_acquisition_body_failed",
                "fixture acquisition body failed",
                503,
            ),
        ):
            with self.assertRaises(WiktionaryAcquisitionError) as failed:
                backend._acquire(NETWORK_EXACT_WIKIMEDIA, {})
        self.assertEqual(
            failed.exception.code,
            "capacity_reservation_close_failed_after_operation",
        )
        self.assertEqual(
            failed.exception.original_error_code,
            "fixture_acquisition_body_failed",
        )
        self.assertEqual(
            failed.exception.cleanup_evidence,
            {
                "status": "failed",
                "cleanup_error": "capacity_ledger_write_failed",
            },
        )

    @staticmethod
    def command(operation="plan"):
        return {
            "operation": operation,
            "expected_state": "absent",
            "expected_version": 0,
            "network_authority": (
                NETWORK_EXACT_WIKIMEDIA if operation == "acquire" else "none"
            ),
        }

    def test_append_only_partial_resume_rejects_unproven_completion_and_tamper(self):
        backend = FakeBackend(self.clock, done=False)
        manager = WiktionaryAcquisitionJobManager(
            self.state, backend=backend, clock=self.clock
        )
        queued = manager.submit(self.command("acquire"), "acquire-one")
        expected_job = "wiktionary-acquisition-job:sha256:" + hashlib.sha256(
            (
                "hapa.language.wiktionary-acquisition-job.v2\x00"
                + LOCK_SHA256
                + "\x00acquire-one"
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(queued["job_id"], expected_job)
        self.assertNotEqual(
            queued["job_id"],
            "wiktionary-acquisition-job:sha256:"
            + hashlib.sha256(
                b"hapa.language.wiktionary-acquisition-job\x00acquire-one"
            ).hexdigest(),
        )
        replay = manager.submit(self.command("acquire"), "acquire-one")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(queued["job_id"], replay["job_id"])

        partial = manager.run_once()
        self.assertEqual(partial["state"], "partial")
        self.assertEqual(partial["progress"]["member_index"], 1)
        self.assertFalse(partial["queryable"])
        self.assertFalse(partial["backup_verified"])
        backend.done = True
        rejected = manager.run_once()
        self.assertEqual(rejected["state"], "failed")
        self.assertEqual(
            rejected["error"]["code"], "deep_verification_evidence_invalid"
        )
        self.assertEqual(backend.executions[-1][2]["member_index"], 1)

        event_root = (
            self.state
            / "data-foundation"
            / "wiktionary-acquisition-jobs"
            / "events"
        )
        event = sorted(event_root.glob("*.json"))[-1]
        value = json.loads(event.read_text(encoding="utf-8"))
        value["state"] = "complete"
        event.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(WiktionaryAcquisitionJobError) as denied:
            manager.list_jobs()
        self.assertEqual(denied.exception.code, "job_ledger_invalid")

    def test_closed_commands_network_authority_and_stale_capacity(self):
        manager = WiktionaryAcquisitionJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        with self.assertRaises(WiktionaryAcquisitionJobError) as no_authority:
            manager.submit(
                {**self.command("acquire"), "network_authority": "none"},
                "denied",
            )
        self.assertEqual(no_authority.exception.code, "network_authority_required")
        with self.assertRaises(WiktionaryAcquisitionJobError) as caller_url:
            manager.submit({**self.command(), "url": "https://example.test"}, "url")
        self.assertEqual(caller_url.exception.code, "invalid_job_command")

        stale_root = self.state / "stale"
        stale_root.mkdir()
        backend = FakeBackend(self.clock, stale=True)
        stale = WiktionaryAcquisitionJobManager(
            stale_root, backend=backend, clock=self.clock
        )
        stale.submit(self.command("acquire"), "stale")
        result = stale.run_once()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["error"]["code"], "capacity_receipt_stale")
        self.assertEqual(backend.executions, [])

    def test_shared_device_reservation_blocks_cross_operation_overcommit(self):
        gib = 1024**3
        control = self.state / "capacity-control"
        state = self.state / "application-state"
        state.mkdir()

        def probe(_path):
            return {
                "volume_total_bytes": 400 * gib,
                "immediately_free_bytes": 200 * gib,
                "important_usage_available_bytes": None,
                "estimated_reclaimable_bytes": None,
                "important_usage_measurement": {
                    "provider": "fixture",
                    "status": "unavailable",
                },
            }

        coordinator = CapacityReservationCoordinator(
            control,
            create_registry=True,
            capacity_probe=probe,
        )
        other = coordinator.acquire(
            target_path=state,
            operation_id="other-build",
            operation_type="wikidict_current_build",
            build_peak_bytes=120 * gib,
            untouched_reserve_bytes=64 * gib,
            idempotency_key="other-build-one",
        )
        backend = WiktionaryAcquisitionJobBackend(
            state,
            capacity_registry_root=control,
            capacity_coordinator=coordinator,
        )
        try:
            with self.assertRaises(WiktionaryAcquisitionError) as denied:
                backend.execute(
                    "acquire",
                    network_authority=NETWORK_EXACT_WIKIMEDIA,
                    checkpoint={},
                )
            self.assertEqual(denied.exception.code, "capacity_reservation_denied")
        finally:
            other.close()

        with self.assertRaises(WiktionaryAcquisitionJobError) as overlap:
            WiktionaryAcquisitionJobBackend(
                state,
                capacity_registry_root=state / "replaceable-control",
            )
        self.assertEqual(overlap.exception.code, "capacity_control_state_overlap")

    def test_successful_backend_step_binds_shared_receipt_and_callbacks(self):
        state = self.state / "application-state-success"
        state.mkdir(mode=0o700)

        class FixtureLease:
            def __init__(self):
                self.checks = []
                self.closed = False
                self.receipt = {
                    "receipt_sha256": "a" * 64,
                    "measured_at": "2026-07-17T05:00:00.000Z",
                    "expires_at": "2026-07-17T05:05:00.000Z",
                    "build_peak_bytes": 10_760_169_953,
                    "untouched_reserve_bytes": 68_719_476_736,
                }

            def __enter__(self):
                return self

            def __exit__(self, _kind, _value, _traceback):
                self.closed = True
                return False

            def check(self, *, force=False):
                self.checks.append(force)
                return {"ok": True}

        class FixtureCoordinator:
            def __init__(self, lease):
                self.lease = lease
                self.request = None

            def acquire(self, **kwargs):
                self.request = kwargs
                return self.lease

        class FixtureAcquirer:
            def __init__(self, _state_root, *, create):
                self.specs = [
                    SimpleNamespace(
                        member_id="wiktionary:en:20260701:dumpstatus",
                        language="en",
                        expected_bytes=10,
                    )
                ]
                self.create = create

            def acquire_artifact(
                self,
                member_id,
                *,
                allow_network,
                byte_budget,
                progress,
            ):
                self.member_id = member_id
                self.byte_budget = byte_budget
                self.allow_network = allow_network
                progress(False)
                progress(True)
                return {
                    "verified": False,
                    "expected_bytes": 10,
                    "observed_bytes": 5,
                }

        lease = FixtureLease()
        coordinator = FixtureCoordinator(lease)
        backend = WiktionaryAcquisitionJobBackend(
            state,
            acquirer_factory=FixtureAcquirer,
            capacity_registry_root=self.state / "success-capacity-control",
            capacity_coordinator=coordinator,
        )
        step = backend.execute(
            "acquire",
            network_authority=NETWORK_EXACT_WIKIMEDIA,
            checkpoint={},
        )
        self.assertFalse(step.done)
        self.assertTrue(lease.closed)
        self.assertIn(False, lease.checks)
        self.assertGreaterEqual(lease.checks.count(True), 2)
        self.assertEqual(
            step.capacity_reservation["shared_capacity_receipt_sha256"],
            "a" * 64,
        )
        self.assertTrue(
            step.capacity_reservation["shared_capacity_reserved"]
        )
        self.assertEqual(
            coordinator.request["operation_type"], "wiktionary_acquisition"
        )
        self.assertEqual(
            coordinator.request["build_peak_bytes"], 10_760_169_953
        )
        self.assertEqual(
            coordinator.request["target_path"], state
        )


class WiktionaryAcquisitionSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.state
        )
        self.backend = BlockingBackend(lambda: datetime.now(timezone.utc))
        self.manager = WiktionaryAcquisitionJobManager(
            self.state, backend=self.backend
        )
        self.service._wiktionary_acquisition_job_manager = self.manager
        self.server = create_server(port=0, service=self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port

    def tearDown(self):
        self.backend.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        request_headers = {"Host": self.host}
        request_headers.update(headers or {})
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        result = response.status, dict(response.getheaders()), payload
        connection.close()
        return result

    def test_protected_status_api_csrf_enqueue_and_cli_api_dry_run_parity(self):
        token = {"Authorization": "Bearer " + self.server.api_token}
        status = self.request(
            "GET", "/v1/data-foundation/wiktionary-acquisition", headers=token
        )
        self.assertEqual(status[0], 200, status)
        self.assertEqual(status[2]["expected_members"], 18)
        self.assertEqual(status[2]["expected_relations"], 6)
        self.assertEqual(status[2]["expected_total_bytes"], 2_161_846_753)
        self.assertEqual(status[2]["expected_metadata_bytes"], 169_059)
        self.assertEqual(status[2]["expected_xml_bytes"], 2_161_677_694)
        self.assertEqual(len(status[2]["members"]), 6)
        self.assertTrue(
            all(len(row["artifacts"]) == 3 for row in status[2]["members"])
        )
        self.assertEqual(
            [row["dumpstatus_job"] for row in status[2]["members"]],
            [
                "articlesdumprecombine",
                "articlesdump",
                "articlesdump",
                "articlesdumprecombine",
                "articlesdump",
                "articlesdump",
            ],
        )
        self.assertFalse(status[2]["queryable"])

        command = self.command = {
            "operation": "plan",
            "expected_state": "absent",
            "expected_version": 0,
            "network_authority": "none",
            "dry_run": True,
        }
        api = self.request(
            "POST",
            "/v1/data-foundation/wiktionary-acquisition/jobs",
            command,
            token,
        )
        self.assertEqual(api[0], 200, api)
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            [
                "--state-root",
                str(self.state),
                "data",
                "wiktionary",
                "plan",
                "--dry-run",
            ],
            stdin=io.StringIO(""),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(json.loads(stdout.getvalue()), api[2])

        stored = {**command, "dry_run": False}
        self.assertEqual(
            self.request(
                "POST",
                "/v1/data-foundation/wiktionary-acquisition/jobs",
                stored,
            )[0],
            403,
        )
        route_pairs = {(method, path) for method, path, *_ in ROUTE_INVENTORY}
        self.assertIn(
            ("POST", "/v1/data-foundation/wiktionary-acquisition/jobs"),
            route_pairs,
        )
        self.assertIn(
            (
                "POST",
                "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}/actions",
            ),
            route_pairs,
        )


class WiktionaryAcquisitionUiTests(unittest.TestCase):
    def test_resident_controls_and_closed_browser_models(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        for token in (
            'id="wiktionary-acquisition-state" data-state="unavailable" role="status" aria-live="polite"',
            'id="wiktionary-acquisition-job-operation"',
            'id="wiktionary-acquisition-network-authority" type="checkbox" disabled',
            'data-endpoint="/v1/data-foundation/wiktionary-acquisition/jobs" disabled',
            'id="wiktionary-acquisition-job-cancel" type="button" disabled',
            'id="wiktionary-acquisition-job-resume" type="button" disabled',
            'id="wiktionary-acquisition-job-recover" type="button" disabled',
        ):
            self.assertIn(token, html)
        for token in (
            '"allow_exact_locked_wikimedia_https"',
            '"X-Hapa-CSRF": state.csrf',
            'wiktionaryAcquisitionJobActionPath(job.id)',
            'No caller URL, mirror, “latest” alias, filename, or destination path is accepted.',
        ):
            self.assertIn(token, app + html)

        harness = r'''
const fs=require("fs"),vm=require("vm");
const source=fs.readFileSync("web/app.js","utf8");
const prefix=source.split("(function () {\n  \"use strict\";\n\n  const ROUTES")[0];
const context={console,URLSearchParams,TextEncoder,crypto:require("crypto").webcrypto};
context.globalThis=context; vm.createContext(context); vm.runInContext(prefix,context);
const sizes=[1609343112,70997844,91625578,280761920,61628424,47320816];
const languages=["en","it","ja","zh","vi","ko"];
const status={
  ok:true,schema_version:"hapa.language.wiktionary-acquisition-status.v3",
  source_lock_id:"source-lock:wiktionary:core-six:20260701",source_lock_sha256:"a".repeat(64),snapshot_date:"20260701",
  read_only:true,network_used_by_status:false,state_mutated_by_status:false,queryable:false,extraction_performed:false,backup_verified:false,promotion_allowed:false,
  expected_members:18,expected_relations:6,receipt_members:0,relation_receipts:0,verified_members:0,verified_relations:0,partial_members:0,quarantined_members:0,missing_members:18,
  expected_total_bytes:2161846753,expected_metadata_bytes:169059,expected_xml_bytes:2161677694,downloaded_bytes_lower_bound:0,cohort_receipt_present:false,cohort_sealed:false,cohort_receipt_sha256:null,inventory_sha256:null,integrity_evaluation:"receipt_and_length_only_no_current_content_rehash",truth_state:"not_started",
  members:languages.map((language,index)=>{
    const meta=index===0?[59271,20972]:index===3?[21501,6672]:[11921+(index===2?6:index===4?3:index===5?-2:0),3238];
    const artifactSizes=[meta[0],meta[1],sizes[index]];
    const roles=["dumpstatus_json","publisher_sha1_manifest","pages_articles_xml_bz2"];
    const suffixes=["dumpstatus","sha1sums","pages-articles"];
    return {language,relation_id:`wiktionary:${language}:20260701:pages-articles`,dumpstatus_job:["en","zh"].includes(language)?"articlesdumprecombine":"articlesdump",expected_artifacts:3,receipt_artifacts:0,verified_artifacts:0,relation_receipt_present:false,relation_verified:false,current_integrity:"not_available",relation_receipt_sha256:null,expected_bytes:artifactSizes.reduce((a,b)=>a+b,0),expected_xml_bytes:sizes[index],partial_bytes:0,acquisition_state:"missing",path_disclosed:false,url_disclosed:false,artifacts:artifactSizes.map((expected_bytes,i)=>({member_id:`wiktionary:${language}:20260701:${suffixes[i]}`,role:roles[i],expected_bytes,partial_bytes:0,acquisition_state:"missing",receipt_present:false,verified:false,current_integrity:"not_available",local_sha256:null,path_disclosed:false,url_disclosed:false}))};
  }),
  rights:{attribution_required:true,share_alike:true,contributor_history_required:true},
  production_readiness:{ready:false,blockers:["atomic_18_member_6_relation_cohort_present"],toolchain_debt_codes:["offline_clean_install_not_proven"],accepted_for_teaching:false,queryable:false,extraction_performed:false}
};
const job={
  ok:true,schema_version:"hapa.language.wiktionary-acquisition-job.v2",job_id:"wiktionary-acquisition-job:sha256:"+"b".repeat(64),
  operation:"acquire",state:"partial",version:3,network_authority:"allow_exact_locked_wikimedia_https",network_authorized:true,
  progress:{phase:"acquire",basis_points:2000,completed_members:1,total_members:6,current_language:"it",current_member_id:"wiktionary:it:20260701:pages-articles"},
  error:null,receipt_sha256:"c".repeat(64),activation_performed:false,queryable:false,extraction_performed:false,backup_verified:false,promotion_allowed:false,accepted_for_teaching:false,privacy_class:"local_private",export_class:"never"
};
const validStatus=context.HapaDataFoundation.wiktionaryAcquisition(status);
const overclaimStatus=context.HapaDataFoundation.wiktionaryAcquisition({...status,queryable:true});
const validJob=context.HapaDataFoundation.wiktionaryAcquisitionJob(job);
const overclaimJob=context.HapaDataFoundation.wiktionaryAcquisitionJob({...job,backup_verified:true});
const list=context.HapaDataFoundation.wiktionaryAcquisitionJobs({ok:true,schema_version:"hapa.language.wiktionary-acquisition-job-list.v2",results_redacted:true,items:[job],total:1,bounded:true});
console.log(JSON.stringify({validStatus,overclaimStatus,validJob,overclaimJob,list}));
'''
        result = subprocess.run(
            ["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["validStatus"]["expectedMembers"], 18)
        self.assertEqual(value["validStatus"]["expectedRelations"], 6)
        self.assertIsNone(value["overclaimStatus"])
        self.assertEqual(value["validJob"]["state"], "partial")
        self.assertIsNone(value["overclaimJob"])
        self.assertEqual(value["list"]["items"][0]["operation"], "acquire")


if __name__ == "__main__":
    unittest.main()
