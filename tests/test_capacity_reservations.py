import json
import os
import stat
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hapa_language.capacity_reservations import (
    CapacityReservationCoordinator,
    CapacityReservationError,
    capacity_control_root,
)


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 7, 17, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += timedelta(seconds=seconds)


def capacity(total=1000, free=100, important=100):
    def probe(_path):
        return {
            "volume_total_bytes": total,
            "immediately_free_bytes": free,
            "important_usage_available_bytes": important,
            "estimated_reclaimable_bytes": important - free,
            "important_usage_measurement": {
                "status": "fixture",
                "provider": "test",
            },
        }

    return probe


class CapacityReservationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.target_a = self.root / "a"
        self.target_b = self.root / "b"
        self.target_a.mkdir()
        self.target_b.mkdir()
        self.clock = Clock()
        self.markers = {101: "start-a", 202: "start-b"}
        self.boot = "boot-a"

    def tearDown(self):
        self.temporary.cleanup()

    def coordinator(self, *, pid=101, probe=None, boot=None, lease=30):
        return CapacityReservationCoordinator(
            self.root,
            pid=pid,
            lease_seconds=lease,
            now=self.clock,
            boot_marker=lambda: self.boot if boot is None else boot,
            process_start_marker=lambda selected: self.markers.get(selected),
            capacity_probe=probe or capacity(),
        )

    def acquire(self, coordinator, *, target=None, peak=20, key="one", operation="op"):
        return coordinator.acquire(
            target_path=target or self.target_a,
            operation_id=operation,
            operation_type="test_operation",
            build_peak_bytes=peak,
            untouched_reserve_bytes=10,
            idempotency_key=key,
        )

    def leave_pending_release(self, *, key):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key=key)
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        prior = ledger.read_bytes()
        real_write = os.write
        writes = {"count": 0}

        def short_then_fail(descriptor, value):
            writes["count"] += 1
            if writes["count"] == 1:
                return real_write(descriptor, bytes(value[:11]))
            raise OSError("fixture torn append")

        with mock.patch(
            "hapa_language.capacity_reservations.os.write",
            side_effect=short_then_fail,
        ), mock.patch(
            "hapa_language.capacity_reservations.os.ftruncate",
            side_effect=OSError("fixture rollback failure"),
        ):
            with self.assertRaises(CapacityReservationError) as failed:
                lease.close()
        self.assertEqual(failed.exception.code, "capacity_ledger_rollback_failed")
        intent = next(
            candidate
            for candidate in ledger.parent.glob(
                "events.jsonl.append-intent-*.json"
            )
            if json.loads(candidate.read_text())["event"]["event_type"]
            == "released"
        )
        self.assertTrue(intent.is_file())
        return coordinator, lease, ledger, intent, prior

    @staticmethod
    def intent_stage_alias(intent):
        identity = (int(intent.stat().st_dev), int(intent.stat().st_ino))
        matches = []
        for candidate in intent.parent.glob(".capacity-append-intent-stage-*"):
            details = candidate.lstat()
            if (int(details.st_dev), int(details.st_ino)) == identity:
                matches.append(candidate)
        if len(matches) != 1:
            raise AssertionError("fixture intent must have one retained stage alias")
        return matches[0]

    def test_receipt_binds_required_capacity_and_process_fields(self):
        lease = self.acquire(self.coordinator())
        receipt = lease.receipt
        self.assertEqual(receipt["operation_id"], "op")
        self.assertEqual(receipt["operation_type"], "test_operation")
        self.assertEqual(receipt["build_peak_bytes"], 20)
        self.assertEqual(receipt["untouched_reserve_bytes"], 10)
        self.assertEqual(receipt["volume_total_bytes"], 1000)
        self.assertEqual(receipt["immediately_free_bytes"], 100)
        self.assertEqual(receipt["important_usage_available_bytes"], 100)
        self.assertEqual(receipt["estimated_reclaimable_bytes"], 0)
        self.assertEqual(receipt["process_identity"]["pid"], 101)
        self.assertEqual(receipt["process_identity"]["process_start_marker"], "start-a")
        self.assertEqual(receipt["process_identity"]["boot_marker"], "boot-a")
        self.assertEqual(receipt["idempotency_key"], "one")
        self.assertEqual(receipt["result"], "capacity_reserved")
        lease.close()

    def test_same_device_aggregate_prevents_overcommit(self):
        coordinator = self.coordinator()
        first = self.acquire(coordinator, target=self.target_a, peak=60, key="first")
        with self.assertRaises(CapacityReservationError) as blocked:
            self.acquire(coordinator, target=self.target_b, peak=40, key="second")
        self.assertEqual(blocked.exception.code, "capacity_reservation_denied")
        status = coordinator.status(self.target_b)
        self.assertEqual(status["active_reservation_count"], 1)
        self.assertEqual(status["aggregate_reserved_peak_bytes"], 60)
        self.assertEqual(status["queued_reservation_count"], 0)
        self.assertEqual(status["recent_denials"][-1]["reason"], "aggregate_capacity_unavailable")
        self.assertEqual(
            status["recent_denials"][-1]["queue_state"],
            "not_queued_explicit_retry_required",
        )
        self.assertNotIn("second", json.dumps(status))
        first.close()

    def test_concurrent_admission_is_atomic(self):
        barrier = threading.Barrier(3)
        outcomes = []

        def attempt(index):
            coordinator = self.coordinator()
            barrier.wait(timeout=5)
            try:
                lease = self.acquire(
                    coordinator, peak=60, key="parallel-%d" % index, operation="op-%d" % index
                )
            except CapacityReservationError as exc:
                outcomes.append(("blocked", exc.code, None))
            else:
                outcomes.append(("admitted", None, lease))

        threads = [threading.Thread(target=attempt, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=5)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual([item[0] for item in outcomes].count("admitted"), 1)
        self.assertEqual([item[0] for item in outcomes].count("blocked"), 1)
        for outcome, _code, lease in outcomes:
            if outcome == "admitted":
                lease.close()

    def test_canonical_control_aggregates_concurrent_cross_operation_targets(self):
        control = self.root / "canonical-control"
        self.assertEqual(capacity_control_root(control), control)
        barrier = threading.Barrier(3)
        outcomes = []
        operation_types = ("wikidict_current_build", "full_data_backup")

        def attempt(index):
            coordinator = CapacityReservationCoordinator(
                capacity_control_root(control),
                create_registry=True,
                pid=101,
                lease_seconds=30,
                now=self.clock,
                boot_marker=lambda: self.boot,
                process_start_marker=lambda selected: self.markers.get(selected),
                capacity_probe=capacity(),
            )
            barrier.wait(timeout=5)
            try:
                lease = coordinator.acquire(
                    target_path=(self.target_a, self.target_b)[index],
                    operation_id="cross-operation-%d" % index,
                    operation_type=operation_types[index],
                    build_peak_bytes=60,
                    untouched_reserve_bytes=10,
                    idempotency_key="cross-operation-%d" % index,
                )
            except CapacityReservationError as exc:
                outcomes.append(("blocked", exc.code, None))
            else:
                outcomes.append(("admitted", None, lease))

        threads = [
            threading.Thread(target=attempt, args=(index,)) for index in range(2)
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=5)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual([item[0] for item in outcomes].count("admitted"), 1)
        self.assertEqual([item[0] for item in outcomes].count("blocked"), 1)
        self.assertEqual(
            [item[1] for item in outcomes if item[0] == "blocked"],
            ["capacity_reservation_denied"],
        )
        ledgers = list(
            (control / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        self.assertEqual(len(ledgers), 1)
        events = [json.loads(line) for line in ledgers[0].read_text().splitlines()]
        self.assertEqual(
            sorted(
                item.get("receipt", {}).get("operation_type")
                or item.get("denial", {}).get("operation_type")
                for item in events
            ),
            sorted(operation_types),
        )
        for outcome, _code, lease in outcomes:
            if outcome == "admitted":
                lease.close()

    def test_idempotency_replays_active_and_rejects_drift_or_closed_reuse(self):
        coordinator = self.coordinator()
        first = self.acquire(coordinator)
        replay = self.acquire(coordinator)
        self.assertEqual(replay.reservation_id, first.reservation_id)
        with self.assertRaises(CapacityReservationError) as conflict:
            self.acquire(coordinator, peak=21)
        self.assertEqual(conflict.exception.code, "capacity_idempotency_conflict")
        first.close()
        with self.assertRaises(CapacityReservationError) as closed:
            self.acquire(coordinator)
        self.assertEqual(closed.exception.code, "capacity_idempotency_closed")

    def test_renew_and_release_are_explicit_and_redacted_status_hides_identity(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator)
        self.clock.advance(5)
        renewed = lease.renew()
        self.assertTrue(renewed["expires_at"].endswith("Z"))
        status = coordinator.status(self.target_a)
        self.assertNotIn("pid", json.dumps(status))
        self.assertNotIn("start-a", json.dumps(status))
        self.assertNotIn("one", json.dumps(status))
        self.assertTrue(status["paths_redacted"])
        released = lease.close()
        self.assertEqual(released["status"], "released")
        self.assertEqual(coordinator.status(self.target_a)["active_reservation_count"], 0)

    def test_runtime_guard_aborts_before_the_untouched_reserve_is_crossed(self):
        observed = {"free": 100}

        def probe(_path):
            return {
                "volume_total_bytes": 1000,
                "immediately_free_bytes": observed["free"],
                "important_usage_available_bytes": observed["free"],
                "estimated_reclaimable_bytes": 0,
                "important_usage_measurement": {
                    "status": "fixture",
                    "provider": "test",
                },
            }

        coordinator = self.coordinator(probe=probe)
        lease = self.acquire(coordinator, peak=20)
        self.assertEqual(lease.receipt["untouched_reserve_bytes"], 10)
        self.assertEqual(lease.receipt["reserve_guard_bytes"], 1)
        observed["free"] = 10
        with self.assertRaises(CapacityReservationError) as guarded:
            lease.check(force=True)
        self.assertEqual(guarded.exception.code, "capacity_reserve_breached")
        # Ten bytes remain: the guard fired at reserve + one, before free
        # space fell below the ten-byte untouched reserve itself.
        with self.assertRaises(CapacityReservationError) as close_guarded:
            lease.close()
        self.assertEqual(close_guarded.exception.code, "capacity_reserve_breached")
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        self.assertEqual(
            json.loads(ledger.read_text().splitlines()[-1])["reason"],
            "capacity_guard_failed",
        )

    def test_measurement_reclaimable_arithmetic_is_closed(self):
        inconsistent = capacity(total=1000, free=100, important=150)

        def probe(path):
            value = inconsistent(path)
            value["estimated_reclaimable_bytes"] = 49
            return value

        with self.assertRaises(CapacityReservationError) as invalid:
            self.acquire(self.coordinator(probe=probe))
        self.assertEqual(invalid.exception.code, "capacity_measurement_invalid")

    def test_renewal_and_denial_projection_reject_optional_capacity_drift(self):
        def rewrite(ledger, coordinator, mutate):
            events = [json.loads(line) for line in ledger.read_text().splitlines()]
            mutate(events)
            previous = None
            for sequence, event in enumerate(events, 1):
                event["sequence"] = sequence
                event["previous_event_sha256"] = previous
                event["event_sha256"] = coordinator._event_digest(event)
                previous = event["event_sha256"]
            ledger.write_text(
                "".join(
                    json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    + "\n"
                    for event in events
                ),
                encoding="utf-8",
            )

        renewal_root = self.root / "renewal-projection"
        renewal_root.mkdir()
        renewal_target = renewal_root / "target"
        renewal_target.mkdir()
        renewal = CapacityReservationCoordinator(
            renewal_root,
            pid=101,
            lease_seconds=30,
            now=self.clock,
            boot_marker=lambda: self.boot,
            process_start_marker=lambda selected: self.markers.get(selected),
            capacity_probe=capacity(total=1000, free=100, important=150),
        )
        renewal_lease = self.acquire(
            renewal, target=renewal_target, key="renewal-projection"
        )
        renewal_lease.renew()
        renewal_ledger = next(
            (renewal_root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        rewrite(
            renewal_ledger,
            renewal,
            lambda events: events[1]["measurement"].__setitem__(
                "estimated_reclaimable_bytes", 49
            ),
        )
        with self.assertRaises(CapacityReservationError) as renewal_tampered:
            renewal.status(renewal_target)
        self.assertEqual(
            renewal_tampered.exception.code, "capacity_ledger_tampered"
        )
        renewal_lease._closed = True

        denial_root = self.root / "denial-projection"
        denial_root.mkdir()
        denial_target = denial_root / "target"
        denial_target.mkdir()
        denial = CapacityReservationCoordinator(
            denial_root,
            pid=101,
            lease_seconds=30,
            now=self.clock,
            boot_marker=lambda: self.boot,
            process_start_marker=lambda selected: self.markers.get(selected),
            capacity_probe=capacity(total=1000, free=100, important=100),
        )
        held = self.acquire(
            denial, target=denial_target, peak=60, key="denial-held"
        )
        with self.assertRaises(CapacityReservationError):
            self.acquire(
                denial,
                target=denial_target,
                peak=40,
                key="denial-attempt",
                operation="denial-attempt",
            )
        denial_ledger = next(
            (denial_root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )

        def drift_unknown_pair(events):
            measurement = events[-1]["denial"]["measurement"]
            measurement["important_usage_available_bytes"] = None
            measurement["estimated_reclaimable_bytes"] = 0
            measurement["capacity_basis"] = "immediately_free_conservative_fallback"

        rewrite(denial_ledger, denial, drift_unknown_pair)
        with self.assertRaises(CapacityReservationError) as denial_tampered:
            denial.status(denial_target)
        self.assertEqual(
            denial_tampered.exception.code, "capacity_ledger_tampered"
        )
        held._closed = True

    def test_release_write_failure_leaves_close_retryable_and_ledger_active(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="retryable-release")
        real_release = coordinator.release
        calls = {"count": 0}

        def fail_once(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise CapacityReservationError(
                    "capacity_ledger_write_failed", "fixture release append failed"
                )
            return real_release(*args, **kwargs)

        with mock.patch.object(coordinator, "release", side_effect=fail_once):
            with self.assertRaises(CapacityReservationError) as failed:
                lease.close()
            self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
            self.assertFalse(lease._closed)
            self.assertEqual(
                coordinator.status(self.target_a)["active_reservation_count"], 1
            )
            self.assertEqual(lease.close()["status"], "released")
        self.assertEqual(
            coordinator.status(self.target_a)["active_reservation_count"], 0
        )

    def test_torn_release_append_restores_prior_bytes_and_close_retries(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="torn-release-append")
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        prior = ledger.read_bytes()
        real_write = os.write
        calls = {"count": 0}

        def short_then_fail(descriptor, value):
            calls["count"] += 1
            if calls["count"] == 1:
                return real_write(descriptor, bytes(value[:11]))
            if calls["count"] == 2:
                raise OSError("fixture torn append")
            return real_write(descriptor, value)

        with mock.patch(
            "hapa_language.capacity_reservations.os.write",
            side_effect=short_then_fail,
        ):
            with self.assertRaises(CapacityReservationError) as failed:
                lease.close()
            self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
            self.assertFalse(lease._closed)
            self.assertEqual(ledger.read_bytes(), prior)
            self.assertEqual(
                coordinator.status(self.target_a)["active_reservation_count"], 1
            )
            self.assertEqual(lease.close()["status"], "released")

        status = coordinator.status(self.target_a)
        self.assertEqual(status["active_reservation_count"], 0)
        events = [json.loads(line) for line in ledger.read_text().splitlines()]
        self.assertEqual(
            [event["event_type"] for event in events],
            ["admitted", "released"],
        )
        self.assertEqual(
            sum(event["event_type"] == "released" for event in events), 1
        )

    def test_torn_release_with_failed_rollback_repairs_from_exact_intent(self):
        for rollback_mode in ("truncate", "fsync"):
            with self.subTest(rollback_mode=rollback_mode):
                coordinator = self.coordinator()
                lease = self.acquire(
                    coordinator, key="intent-repair-" + rollback_mode
                )
                ledger = next(
                    (self.root / "capacity-reservations" / "devices").glob(
                        "*/events.jsonl"
                    )
                )
                prior = ledger.read_bytes()
                real_write = os.write
                real_ftruncate = os.ftruncate
                real_fsync = os.fsync
                append_failed = {"value": False}
                writes = {"count": 0}
                rollback_failed = {"value": False}

                def short_then_fail(descriptor, value):
                    writes["count"] += 1
                    if writes["count"] == 1:
                        return real_write(descriptor, bytes(value[:11]))
                    if writes["count"] == 2:
                        append_failed["value"] = True
                        raise OSError("fixture torn append")
                    return real_write(descriptor, value)

                def fail_truncate_once(descriptor, length):
                    if (
                        rollback_mode == "truncate"
                        and append_failed["value"]
                        and not rollback_failed["value"]
                    ):
                        rollback_failed["value"] = True
                        raise OSError("fixture rollback truncate failure")
                    return real_ftruncate(descriptor, length)

                def fail_rollback_fsync_once(descriptor):
                    if (
                        rollback_mode == "fsync"
                        and append_failed["value"]
                        and not rollback_failed["value"]
                        and os.fstat(descriptor).st_ino == ledger.stat().st_ino
                        and os.fstat(descriptor).st_size == len(prior)
                    ):
                        rollback_failed["value"] = True
                        raise OSError("fixture rollback fsync failure")
                    return real_fsync(descriptor)

                with mock.patch(
                    "hapa_language.capacity_reservations.os.write",
                    side_effect=short_then_fail,
                ), mock.patch(
                    "hapa_language.capacity_reservations.os.ftruncate",
                    side_effect=fail_truncate_once,
                ), mock.patch(
                    "hapa_language.capacity_reservations.os.fsync",
                    side_effect=fail_rollback_fsync_once,
                ):
                    with self.assertRaises(CapacityReservationError) as failed:
                        lease.close()
                self.assertEqual(
                    failed.exception.code, "capacity_ledger_rollback_failed"
                )
                self.assertFalse(lease._closed)
                self.assertTrue(rollback_failed["value"])
                intent = next(
                    candidate
                    for candidate in ledger.parent.glob(
                        "events.jsonl.append-intent-*.json"
                    )
                    if json.loads(candidate.read_text())["event"]["event_type"]
                    == "released"
                )
                self.assertTrue(intent.is_file())
                if rollback_mode == "truncate":
                    self.assertEqual(len(ledger.read_bytes()), len(prior) + 11)
                    self.assertTrue(ledger.read_bytes().startswith(prior))
                else:
                    self.assertEqual(ledger.read_bytes(), prior)

                # Status holds the device lock and may repair only the exact
                # candidate prefix proven by the durable append intent.
                status = coordinator.status(self.target_a)
                self.assertEqual(status["active_reservation_count"], 1)
                self.assertEqual(ledger.read_bytes(), prior)
                self.assertTrue(intent.exists())
                self.assertEqual(lease.close()["status"], "released")
                self.assertEqual(
                    coordinator.status(self.target_a)["active_reservation_count"],
                    0,
                )

    def test_append_intent_recovers_exact_hardlink_publication_crash(self):
        coordinator, lease, ledger, intent, prior = self.leave_pending_release(
            key="hardlink-publication-recovery"
        )
        alias = self.intent_stage_alias(intent)
        self.assertEqual(intent.stat().st_nlink, 2)

        status = coordinator.status(self.target_a)
        self.assertEqual(status["active_reservation_count"], 1)
        self.assertEqual(ledger.read_bytes(), prior)
        self.assertTrue(alias.is_file())
        self.assertEqual(alias.stat().st_nlink, 2)
        self.assertTrue(intent.exists())
        self.assertEqual(lease.close()["status"], "released")
        fresh = coordinator.status(self.target_a)
        self.assertEqual(fresh["active_reservation_count"], 0)
        retained = list(
            ledger.parent.glob("events.jsonl.append-intent-*.json")
        )
        self.assertEqual(len(retained), 3)
        self.assertTrue(all(candidate.exists() for candidate in retained))

    def test_append_intent_extra_hardlink_alias_is_tamper(self):
        coordinator, lease, _ledger, intent, _prior = self.leave_pending_release(
            key="hardlink-publication-extra-alias"
        )
        first = self.intent_stage_alias(intent)
        second = intent.parent / (
            ".capacity-append-intent-stage-" + "c" * 32
        )
        os.link(str(intent), str(second), follow_symlinks=False)

        with self.assertRaises(CapacityReservationError) as blocked:
            coordinator.status(self.target_a)
        self.assertEqual(blocked.exception.code, "capacity_ledger_tampered")
        self.assertTrue(intent.exists())
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        lease._closed = True

    def test_append_intent_mismatched_hardlink_alias_is_tamper(self):
        coordinator, lease, _ledger, intent, _prior = self.leave_pending_release(
            key="hardlink-publication-mismatched-alias"
        )
        original_alias = self.intent_stage_alias(intent)
        alias = intent.parent / ".capacity-append-intent-stage-not-operation-owned"
        os.replace(str(original_alias), str(alias))

        with self.assertRaises(CapacityReservationError) as blocked:
            coordinator.status(self.target_a)
        self.assertEqual(blocked.exception.code, "capacity_ledger_tampered")
        self.assertTrue(intent.exists())
        self.assertTrue(alias.exists())
        lease._closed = True

    def test_append_intent_canonical_replacement_is_never_retired(self):
        coordinator, lease, ledger, intent, _prior = self.leave_pending_release(
            key="canonical-intent-final-transition-replacement"
        )
        original = intent.read_bytes()
        survivor = intent.with_name(intent.name + ".attempt-owned")
        os.replace(str(intent), str(survivor))
        intent.write_bytes(b"unrelated canonical-name replacement\n")
        os.chmod(intent, 0o600)

        with self.assertRaises(CapacityReservationError) as blocked:
            coordinator.status(self.target_a)
        self.assertEqual(blocked.exception.code, "capacity_ledger_tampered")
        self.assertEqual(
            intent.read_bytes(), b"unrelated canonical-name replacement\n"
        )
        self.assertEqual(survivor.read_bytes(), original)
        self.assertTrue(ledger.is_file())
        lease._closed = True

    def test_invalid_measurement_never_poisoned_durable_event_chain(self):
        invalid_probe = capacity()

        def invalid(_path):
            value = invalid_probe(_path)
            value["important_usage_measurement"] = []
            return value

        coordinator = self.coordinator(probe=invalid)
        with self.assertRaises(CapacityReservationError) as rejected:
            self.acquire(coordinator, key="invalid-measurement")
        self.assertEqual(rejected.exception.code, "capacity_measurement_invalid")
        ledgers = list(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        self.assertTrue(not ledgers or ledgers[0].read_bytes() == b"")

        valid = self.acquire(self.coordinator(), key="valid-after-rejection")
        self.assertEqual(valid.close()["status"], "released")

    def test_append_intent_never_authorizes_arbitrary_suffix_truncation(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="intent-tamper-refusal")
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        real_write = os.write
        writes = {"count": 0}

        def short_then_fail(descriptor, value):
            writes["count"] += 1
            if writes["count"] == 1:
                return real_write(descriptor, bytes(value[:11]))
            raise OSError("fixture torn append")

        with mock.patch(
            "hapa_language.capacity_reservations.os.write",
            side_effect=short_then_fail,
        ), mock.patch(
            "hapa_language.capacity_reservations.os.ftruncate",
            side_effect=OSError("fixture rollback failure"),
        ):
            with self.assertRaises(CapacityReservationError):
                lease.close()
        torn = ledger.read_bytes() + b"not-candidate"
        ledger.write_bytes(torn)
        with self.assertRaises(CapacityReservationError) as tampered:
            coordinator.status(self.target_a)
        self.assertEqual(tampered.exception.code, "capacity_ledger_tampered")
        self.assertEqual(ledger.read_bytes(), torn)
        self.assertTrue(
            any(
                json.loads(candidate.read_text())["event"]["event_type"]
                == "released"
                for candidate in ledger.parent.glob(
                    "events.jsonl.append-intent-*.json"
                )
            )
        )
        lease._closed = True

    def test_durable_event_retains_intent_and_retries_as_already_closed(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="committed-intent-retry")
        self.assertEqual(lease.close()["status"], "released")
        self.assertEqual(lease.close()["status"], "already_closed")
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        events = [json.loads(line) for line in ledger.read_text().splitlines()]
        self.assertEqual(
            sum(event["event_type"] == "released" for event in events), 1
        )
        retained = list(
            ledger.parent.glob("events.jsonl.append-intent-*.json")
        )
        self.assertEqual(len(retained), 2)
        self.assertTrue(
            all(candidate.stat().st_nlink == 2 for candidate in retained)
        )

    def test_candidate_projection_precedes_durable_append(self):
        coordinator = self.coordinator()
        valid_measurement = coordinator._measurement(self.target_a)
        poisoned = {**valid_measurement, "important_usage_measurement": []}
        with mock.patch.object(
            coordinator, "_measurement", return_value=poisoned
        ):
            with self.assertRaises(CapacityReservationError) as rejected:
                self.acquire(coordinator, key="preproject-poison")
        self.assertEqual(rejected.exception.code, "capacity_ledger_tampered")
        ledgers = list(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        self.assertTrue(not ledgers or ledgers[0].read_bytes() == b"")
        lease = self.acquire(coordinator, key="preproject-retry")
        self.assertEqual(lease.close()["status"], "released")

    def test_torn_release_response_retries_to_already_closed_ledger_truth(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="torn-release-response")
        real_release = coordinator.release
        calls = {"count": 0}

        def durable_then_error(*args, **kwargs):
            calls["count"] += 1
            result = real_release(*args, **kwargs)
            if calls["count"] == 1:
                raise CapacityReservationError(
                    "capacity_ledger_write_failed",
                    "fixture caller did not observe durable release",
                )
            return result

        with mock.patch.object(
            coordinator, "release", side_effect=durable_then_error
        ):
            with self.assertRaises(CapacityReservationError):
                lease.close()
            self.assertFalse(lease._closed)
            self.assertEqual(
                coordinator.status(self.target_a)["active_reservation_count"], 0
            )
            self.assertEqual(lease.close()["status"], "already_closed")
        self.assertTrue(lease._closed)

    def test_close_never_releases_while_heartbeat_is_alive(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator, key="live-heartbeat")

        class WedgedHeartbeat:
            def is_alive(self):
                return True

            def join(self, timeout=None):
                return None

        lease._thread = WedgedHeartbeat()
        with mock.patch(
            "hapa_language.capacity_reservations.time.monotonic",
            side_effect=[0.0, 31.0],
        ), mock.patch.object(coordinator, "release") as release:
            with self.assertRaises(CapacityReservationError) as alive:
                lease.close()
        self.assertEqual(
            alive.exception.code, "capacity_reservation_heartbeat_join_timeout"
        )
        release.assert_not_called()
        self.assertFalse(lease._closed)
        lease._thread = None
        lease.close()

    def test_context_close_failure_preserves_body_error_and_cleanup_evidence(self):
        lease = self.acquire(self.coordinator(), key="context-cleanup-evidence")
        body_error = RuntimeError("fixture body failure")
        with mock.patch.object(
            lease,
            "close",
            side_effect=CapacityReservationError(
                "capacity_ledger_write_failed", "fixture close failure"
            ),
        ):
            with self.assertRaises(CapacityReservationError) as combined:
                lease.__exit__(RuntimeError, body_error, None)
        self.assertEqual(
            combined.exception.code,
            "capacity_reservation_close_failed_after_operation",
        )
        self.assertEqual(combined.exception.original_error_code, "RuntimeError")
        self.assertEqual(
            combined.exception.cleanup_evidence["cleanup_error"],
            "capacity_ledger_write_failed",
        )
        lease.close()

    def test_close_surfaces_heartbeat_failure_and_release_recovers_expiry(self):
        coordinator = self.coordinator()
        failed = self.acquire(coordinator, key="heartbeat-failed")
        failed._error = CapacityReservationError(
            "capacity_reserve_breached", "fixture heartbeat guard"
        )
        with self.assertRaises(CapacityReservationError) as heartbeat:
            failed.close()
        self.assertEqual(heartbeat.exception.code, "capacity_reserve_breached")

        expired = self.acquire(
            coordinator,
            key="expiry-close",
            operation="expiry-close",
        )
        self.clock.advance(31)
        with self.assertRaises(CapacityReservationError) as closed:
            expired.close()
        self.assertEqual(closed.exception.code, "capacity_reservation_expired")
        ledger = next(
            (self.root / "capacity-reservations" / "devices").glob(
                "*/events.jsonl"
            )
        )
        events = [json.loads(line) for line in ledger.read_text().splitlines()]
        self.assertEqual(events[-2]["event_type"], "admitted")
        self.assertEqual(events[-1]["event_type"], "recovered")
        self.assertEqual(events[-1]["reason"], "lease_expired")

    def test_expiry_crash_pid_reuse_and_reboot_recovery(self):
        cases = (
            ("lease_expired", lambda: self.clock.advance(31)),
            ("process_exited", lambda: self.markers.pop(101)),
            ("pid_reused", lambda: self.markers.__setitem__(101, "different-start")),
            ("reboot_detected", lambda: setattr(self, "boot", "boot-b")),
        )
        for index, (reason, mutate) in enumerate(cases):
            with self.subTest(reason=reason):
                case_root = self.root / ("case-%d" % index)
                case_root.mkdir()
                target = case_root / "target"
                target.mkdir()
                self.markers[101] = "start-a"
                self.boot = "boot-a"
                first = CapacityReservationCoordinator(
                    case_root,
                    pid=101,
                    lease_seconds=30,
                    now=self.clock,
                    boot_marker=lambda: self.boot,
                    process_start_marker=lambda selected: self.markers.get(selected),
                    capacity_probe=capacity(),
                )
                held = self.acquire(first, target=target, peak=80, key="held-%d" % index)
                mutate()
                second = CapacityReservationCoordinator(
                    case_root,
                    pid=202,
                    lease_seconds=30,
                    now=self.clock,
                    boot_marker=lambda: self.boot,
                    process_start_marker=lambda selected: self.markers.get(selected),
                    capacity_probe=capacity(),
                )
                replacement = self.acquire(
                    second,
                    target=target,
                    peak=80,
                    key="replacement-%d" % index,
                    operation="replacement-%d" % index,
                )
                ledger = next((case_root / "capacity-reservations" / "devices").glob("*/events.jsonl"))
                events = [json.loads(line) for line in ledger.read_text().splitlines()]
                recovered = [item for item in events if item["event_type"] == "recovered"]
                self.assertEqual(recovered[-1]["reason"], reason)
                replacement.close()
                # The recovered handle is intentionally not allowed to close a
                # reservation now owned by ledger recovery.
                held._closed = True

    def test_tampering_and_unsafe_permissions_fail_closed(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator)
        ledger = next((self.root / "capacity-reservations" / "devices").glob("*/events.jsonl"))
        raw = bytearray(ledger.read_bytes())
        raw[raw.index(b"capacity_reserved")] = ord("C")
        ledger.write_bytes(raw)
        with self.assertRaises(CapacityReservationError) as tampered:
            coordinator.status(self.target_a)
        self.assertEqual(tampered.exception.code, "capacity_ledger_tampered")
        lease._closed = True

        other = self.root / "unsafe"
        other.mkdir()
        unsafe = CapacityReservationCoordinator(
            other,
            pid=101,
            now=self.clock,
            boot_marker=lambda: self.boot,
            process_start_marker=lambda selected: self.markers.get(selected),
            capacity_probe=capacity(),
        )
        managed = other / "capacity-reservations"
        managed.mkdir(mode=0o755)
        os.chmod(managed, 0o755)
        with self.assertRaises(CapacityReservationError) as permissions:
            unsafe.status(other)
        self.assertEqual(permissions.exception.code, "capacity_ledger_unsafe")

    def test_managed_ledger_is_owner_private_and_append_only(self):
        coordinator = self.coordinator()
        lease = self.acquire(coordinator)
        lease.renew()
        lease.close()
        base = self.root / "capacity-reservations"
        ledger = next((base / "devices").glob("*/events.jsonl"))
        events = [json.loads(line) for line in ledger.read_text().splitlines()]
        self.assertEqual([item["sequence"] for item in events], [1, 2, 3])
        self.assertEqual(
            [item["event_type"] for item in events],
            ["admitted", "renewed", "released"],
        )
        for path in [base, base / "devices", ledger.parent]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        for path in [ledger, ledger.parent / "ledger.lock"]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_status_is_strictly_read_only_and_missing_lock_fails_closed(self):
        coordinator = self.coordinator()
        status = coordinator.status(self.target_a)
        self.assertFalse(status["ledger_present"])
        self.assertFalse((self.root / "capacity-reservations").exists())
        lease = self.acquire(coordinator)
        lock = next((self.root / "capacity-reservations" / "devices").glob("*/ledger.lock"))
        lock.unlink()
        with self.assertRaises(CapacityReservationError) as missing:
            coordinator.status(self.target_a)
        self.assertEqual(missing.exception.code, "capacity_ledger_unsafe")
        self.assertFalse(lock.exists())
        lease._closed = True

    def test_symlink_in_any_existing_ancestor_is_rejected(self):
        real = self.root / "real"
        real.mkdir()
        nested = real / "nested"
        nested.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        coordinator = self.coordinator()
        with self.assertRaises(CapacityReservationError) as unsafe:
            coordinator.status(alias / "nested")
        self.assertEqual(unsafe.exception.code, "capacity_path_unsafe")


if __name__ == "__main__":
    unittest.main()
