import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.capacity_reservations import (
    CapacityReservation,
    CapacityReservationError,
)
from hapa_language.corpus import CorpusError, ReadOnlyCorpusStore
from hapa_language.corpus_query import (
    QUERY_BUILD_STRATEGY_LOW_PEAK,
)
from hapa_language.corpus_query_parity import (
    CorpusQueryParityError,
    PARITY_ESTIMATE_HEADROOM_BYTES,
    PARITY_RECEIPT_SCHEMA,
    SQLITE_LOW_PEAK_COPY_MULTIPLIER,
    SQLITE_TRANSIENT_COPY_MULTIPLIER,
    _require_operation_peak,
    _writable_process_allocations,
    run_query_production_parity,
)
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


class CorpusQueryParityTests(unittest.TestCase):
    def test_capacity_translation_preserves_nested_cleanup_evidence(self):
        from hapa_language import corpus_query_parity as parity_module

        source = CapacityReservationError(
            "capacity_ledger_rollback_failed", "fixture capacity failure"
        )
        source.original_error_code = "OSError"
        source.cleanup_evidence = {
            "status": "pending_repair",
            "cleanup_error": "fixture_cleanup",
        }
        translated = parity_module._translate_capacity_error(source)
        self.assertEqual(translated.code, "capacity_ledger_rollback_failed")
        self.assertEqual(translated.original_error_code, "OSError")
        self.assertEqual(translated.cleanup_evidence, source.cleanup_evidence)

    def test_unlinked_sqlite_temp_fd_is_counted_by_owned_peak_guard(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = int(root.stat().st_dev)
            baseline = tuple(_writable_process_allocations(device))
            path = root / "etilqs_capacity_regression"
            descriptor = os.open(
                str(path), os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
            )
            try:
                path.unlink()
                chunk = b"x" * (1024 * 1024)
                for _index in range(4):
                    os.write(descriptor, chunk)
                os.fsync(descriptor)
                self.assertGreater(int(os.fstat(descriptor).st_blocks), 0)
                with self.assertRaises(CorpusQueryParityError) as overrun:
                    _require_operation_peak(root, device, baseline, 0)
                self.assertEqual(
                    overrun.exception.code, "capacity_estimate_exceeded"
                )
            finally:
                os.close(descriptor)

    def _fixture(self, root: Path):
        fixture = root / "fixture"
        fixture.mkdir()
        registry, contract = make_slice_fixture(fixture)
        owned_state = root / "owned-state"
        corpus, imported, qa, acquisition = import_and_qa(
            fixture,
            owned_state,
            registry,
            contract,
            "2026-07-16T01:00:00.000Z",
        )
        seal = WikidictSliceProjector(corpus, registry).seal(
            imported["import_run_id"], qa["qa_run_id"], acquisition
        )

        selected = root / "selected-read-only-state"
        selected.mkdir()
        database = selected / "retained-corpus.sqlite3"
        source = corpus.connect()
        target = sqlite3.connect(str(database))
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            target.commit()
        finally:
            target.close()
            source.close()
            corpus.close()
        for suffix in ("-journal", "-shm", "-wal"):
            candidate = Path(str(database) + suffix)
            if candidate.exists():
                candidate.unlink()

        registry_path = root / "registry.json"
        registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        acquisition_path = root / "acquisition.json"
        acquisition_path.write_text(
            json.dumps(acquisition, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        seal_path = root / "seal.json"
        seal_path.write_text(
            json.dumps(seal, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        output = root / "output"
        output.mkdir()
        return selected, database, registry_path, acquisition_path, seal_path, output, seal

    def test_immutable_sequential_profiles_full_traversal_restore_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (
                selected,
                database,
                registry,
                acquisition,
                seal_authority,
                output,
                seal,
            ) = self._fixture(root)
            before = database.stat()
            result = run_query_production_parity(
                source_state_root=selected,
                source_database_path=database,
                output_root=output,
                registry_path=registry,
                acquisition_receipt_path=acquisition,
                seal_authority_path=seal_authority,
                baseline_peak_bytes=64 * 1024 * 1024,
                compact_peak_bytes=64 * 1024 * 1024,
                reserve_bytes=0,
                page_limit=2,
                fixture_mode=True,
                capacity_control_root=root / "capacity-control",
            )
            after = database.stat()
            self.assertEqual(result["schema"], PARITY_RECEIPT_SCHEMA)
            self.assertEqual(result["status"], "passed")
            self.assertTrue(result["parity"]["full_cursor_traversal_completed"])
            self.assertEqual(
                result["baseline"]["provider"]["full_scan"]["rows"],
                seal["stable_content"]["inventory_summary"]["physical_row_count"],
            )
            self.assertEqual(
                result["baseline"]["provider"]["provider_report_sha256"],
                result["compact"]["provider"]["provider_report_sha256"],
            )
            self.assertTrue(result["baseline"]["cleanup"]["exact_target_absent"])
            self.assertTrue(result["compact"]["cleanup"]["exact_target_absent"])
            self.assertTrue(Path(result["receipt_path"]).is_file())
            self.assertTrue(Path(result["regenerated_seal_path"]).is_file())
            self.assertFalse(any(path.name.startswith(".hapa-language-query-parity-") for path in output.iterdir()))
            self.assertEqual(
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns),
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
            )
            self.assertFalse(any(Path(str(database) + suffix).exists() for suffix in ("-journal", "-shm", "-wal")))
            self.assertFalse(result["truth_boundary"]["lexical_absence_claimed"])
            self.assertFalse(result["truth_boundary"]["accepted_for_teaching"])
            self.assertEqual(
                result["capacity_reservation"]["sqlite_transient_copy_multiplier"],
                SQLITE_TRANSIENT_COPY_MULTIPLIER,
            )
            self.assertTrue(
                result["baseline"][
                    "peak_includes_sqlite_transient_copy_and_restore"
                ]
            )

    def test_low_peak_strategy_uses_closed_receipts_and_two_copy_peak_floor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (
                selected,
                database,
                registry,
                acquisition,
                seal_authority,
                output,
                seal,
            ) = self._fixture(root)
            result = run_query_production_parity(
                source_state_root=selected,
                source_database_path=database,
                output_root=output,
                registry_path=registry,
                acquisition_receipt_path=acquisition,
                seal_authority_path=seal_authority,
                baseline_peak_bytes=1,
                compact_peak_bytes=1,
                reserve_bytes=0,
                page_limit=2,
                fixture_mode=True,
                build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
                capacity_control_root=root / "capacity-control",
            )
            capacity = result["capacity_reservation"]
            expected_derived = (
                database.stat().st_size * SQLITE_LOW_PEAK_COPY_MULTIPLIER
                + PARITY_ESTIMATE_HEADROOM_BYTES
            )
            self.assertEqual(
                capacity["sqlite_transient_copy_multiplier"],
                SQLITE_LOW_PEAK_COPY_MULTIPLIER,
            )
            self.assertEqual(capacity["derived_peak_bytes"], expected_derived)
            self.assertEqual(
                capacity["effective_baseline_peak_bytes"], expected_derived
            )
            self.assertEqual(
                capacity["effective_compact_peak_bytes"], expected_derived
            )
            self.assertEqual(
                capacity["build_strategy"], QUERY_BUILD_STRATEGY_LOW_PEAK
            )
            self.assertFalse(capacity["full_database_vacuum_copy_assumed"])
            self.assertTrue(
                capacity["derived_peak_is_guarded_floor_not_target_bound"]
            )
            self.assertTrue(capacity["index_sort_and_output_ratio_not_prebounded"])
            for profile in ("baseline", "compact"):
                report = result[profile]
                self.assertEqual(
                    report["build_strategy"]["strategy"],
                    QUERY_BUILD_STRATEGY_LOW_PEAK,
                )
                self.assertFalse(report["full_database_vacuum_copy_created"])
                self.assertFalse(
                    report["peak_includes_sqlite_transient_copy_and_restore"]
                )
                self.assertTrue(report["peak_floor_uses_source_database_proxy"])
                self.assertTrue(
                    report[
                        "peak_floor_does_not_bound_index_sort_or_output_ratio"
                    ]
                )
                self.assertTrue(
                    report["operation_owned_overrun_guard_authoritative"]
                )
                self.assertTrue(report["cleanup"]["exact_target_absent"])
            self.assertEqual(
                result["baseline"]["provider"]["provider_report_sha256"],
                result["compact"]["provider"]["provider_report_sha256"],
            )
            self.assertEqual(
                result["baseline"]["provider"]["full_scan"]["rows"],
                seal["stable_content"]["inventory_summary"][
                    "physical_row_count"
                ],
            )
            self.assertFalse(
                any(
                    path.name.startswith(".hapa-language-query-parity-")
                    for path in output.iterdir()
                )
            )

    def test_capacity_close_failure_removes_all_new_parity_publications(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected, database, registry, acquisition, seal, output, _ = self._fixture(root)
            real_close = CapacityReservation.close
            calls = {"count": 0}

            def fail_once(lease):
                calls["count"] += 1
                if calls["count"] == 1:
                    raise CapacityReservationError(
                        "capacity_ledger_write_failed", "fixture close failure"
                    )
                return real_close(lease)

            with mock.patch.object(CapacityReservation, "close", new=fail_once):
                with self.assertRaises(CorpusQueryParityError) as failed:
                    run_query_production_parity(
                        source_state_root=selected,
                        source_database_path=database,
                        output_root=output,
                        registry_path=registry,
                        acquisition_receipt_path=acquisition,
                        seal_authority_path=seal,
                        baseline_peak_bytes=64 * 1024 * 1024,
                        compact_peak_bytes=64 * 1024 * 1024,
                        reserve_bytes=0,
                        page_limit=2,
                        fixture_mode=True,
                        capacity_control_root=root / "capacity-control",
                    )
            self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
            receipts = output / "query-parity-receipts"
            self.assertFalse(receipts.exists())
            self.assertFalse(
                any(path.name.startswith(".hapa-language-query-parity-") for path in output.iterdir())
            )
            self.assertEqual(calls["count"], 2)

    def test_rollback_preserves_concurrent_parity_receipt_replacement(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected, database, registry, acquisition, seal, output, _ = (
                self._fixture(root)
            )
            real_close = CapacityReservation.close
            calls = {"count": 0}
            evidence = {}

            def replace_then_fail(lease):
                calls["count"] += 1
                if calls["count"] == 1:
                    receipts = sorted(
                        (output / "query-parity-receipts").glob("*.json")
                    )
                    self.assertEqual(len(receipts), 2)
                    victim = receipts[0]
                    survivor = victim.with_name(victim.name + ".attempt-owned")
                    os.replace(str(victim), str(survivor))
                    victim.write_bytes(b"unrelated parity receipt\n")
                    evidence.update(victim=victim, survivor=survivor)
                    raise CapacityReservationError(
                        "capacity_ledger_write_failed", "fixture close failure"
                    )
                return real_close(lease)

            with mock.patch.object(
                CapacityReservation, "close", new=replace_then_fail
            ):
                with self.assertRaises(CorpusQueryParityError) as failed:
                    run_query_production_parity(
                        source_state_root=selected,
                        source_database_path=database,
                        output_root=output,
                        registry_path=registry,
                        acquisition_receipt_path=acquisition,
                        seal_authority_path=seal,
                        baseline_peak_bytes=64 * 1024 * 1024,
                        compact_peak_bytes=64 * 1024 * 1024,
                        reserve_bytes=0,
                        page_limit=2,
                        fixture_mode=True,
                        capacity_control_root=root / "capacity-control",
                    )
            self.assertEqual(
                failed.exception.code, "parity_publication_rollback_failed"
            )
            self.assertEqual(
                failed.exception.original_error_code,
                "capacity_ledger_write_failed",
            )
            self.assertEqual(
                evidence["victim"].read_bytes(), b"unrelated parity receipt\n"
            )
            self.assertTrue(evidence["survivor"].is_file())

    def test_receipt_publication_is_torn_write_safe_and_retryable(self):
        from hapa_language import corpus_query_parity as parity_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected, database, registry, acquisition, seal, output, _ = (
                self._fixture(root)
            )

            def run():
                return run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=output,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=64 * 1024 * 1024,
                    compact_peak_bytes=64 * 1024 * 1024,
                    reserve_bytes=0,
                    page_limit=2,
                    fixture_mode=True,
                    capacity_control_root=root / "capacity-control",
                )

            def partial_then_fail(descriptor, raw):
                os.write(descriptor, bytes(raw[:19]))
                raise OSError("fixture torn parity receipt write")

            with mock.patch(
                "hapa_language.corpus_query_parity._write_receipt_payload",
                side_effect=partial_then_fail,
            ):
                with self.assertRaises(OSError):
                    run()
            receipts_root = output / "query-parity-receipts"
            self.assertFalse(receipts_root.exists())
            self.assertFalse(
                any(
                    path.name.startswith(".hapa-language-query-parity-")
                    for path in output.iterdir()
                )
            )

            first = run()
            seal_path = Path(first["regenerated_seal_path"])
            prior = {
                path.name: path.read_bytes()
                for path in receipts_root.iterdir()
                if path.is_file()
            }
            self.assertIn(seal_path.name, prior)

            with mock.patch(
                "hapa_language.corpus_query_parity._fsync_receipt_file",
                side_effect=OSError("fixture parity receipt fsync failure"),
            ):
                with self.assertRaises(OSError):
                    run()
            self.assertTrue(receipts_root.is_dir())
            self.assertEqual(
                {
                    path.name: path.read_bytes()
                    for path in receipts_root.iterdir()
                    if path.is_file()
                },
                prior,
            )
            self.assertEqual(list(receipts_root.glob(".receipt-stage-*")), [])
            self.assertEqual(seal_path.read_bytes(), prior[seal_path.name])

            retried = run()
            self.assertTrue(Path(retried["receipt_path"]).is_file())
            self.assertEqual(seal_path.read_bytes(), prior[seal_path.name])

    def test_receipt_reader_accepts_and_preserves_exact_crash_alias(self):
        from hapa_language import corpus_query_parity as parity_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "receipt.json"
            value = {"schema": "fixture.parity-receipt.v1", "value": 1}
            parity_module._write_json_exclusive(path, value)
            alias = root / (".receipt-stage-" + "c" * 32)
            os.link(str(path), str(alias), follow_symlinks=False)

            observed, facts = parity_module._read_json(
                path, recover_publication_alias=True
            )
            self.assertEqual(observed, value)
            self.assertFalse(facts["single_link_regular_file"])
            self.assertEqual(path.stat().st_nlink, 2)
            self.assertEqual(alias.read_bytes(), path.read_bytes())

    def test_fail_closed_overlap_sidecar_capacity_and_direct_registry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selected, database, registry, acquisition, seal, output, _ = self._fixture(root)
            with self.assertRaises(CorpusQueryParityError) as overlap:
                run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=selected,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=1,
                    compact_peak_bytes=1,
                    reserve_bytes=0,
                    fixture_mode=True,
                    capacity_control_root=root / "capacity-control",
                )
            self.assertEqual(overlap.exception.code, "source_output_overlap")

            nested_control = output / "replaceable-capacity-control"
            with self.assertRaises(CorpusQueryParityError) as control_overlap:
                run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=output,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=1,
                    compact_peak_bytes=1,
                    reserve_bytes=0,
                    page_limit=2,
                    fixture_mode=True,
                    capacity_control_root=nested_control,
                )
            self.assertEqual(
                control_overlap.exception.code, "capacity_control_output_overlap"
            )
            self.assertFalse(nested_control.exists())

            for label, selected_input in (
                ("database", database),
                ("acquisition", acquisition),
                ("seal", seal),
                ("registry", registry),
            ):
                with self.subTest(capacity_input=label):
                    authority_control = root / (label + "-authority-control")
                    authority_control.mkdir()
                    nested = authority_control / selected_input.name
                    nested.write_bytes(selected_input.read_bytes())
                    arguments = {
                        "source_database_path": database,
                        "registry_path": registry,
                        "acquisition_receipt_path": acquisition,
                        "seal_authority_path": seal,
                    }
                    arguments[
                        {
                            "database": "source_database_path",
                            "acquisition": "acquisition_receipt_path",
                            "seal": "seal_authority_path",
                            "registry": "registry_path",
                        }[label]
                    ] = nested
                    with self.assertRaises(
                        CorpusQueryParityError
                    ) as input_overlap:
                        run_query_production_parity(
                            source_state_root=selected,
                            output_root=output,
                            baseline_peak_bytes=1,
                            compact_peak_bytes=1,
                            reserve_bytes=0,
                            page_limit=2,
                            fixture_mode=True,
                            capacity_control_root=authority_control,
                            **arguments,
                        )
                    self.assertEqual(
                        input_overlap.exception.code,
                        "capacity_control_input_overlap",
                    )

            Path(str(database) + "-wal").write_bytes(b"not-quiescent")
            with self.assertRaises(CorpusError):
                ReadOnlyCorpusStore(selected, database_path=database)
            Path(str(database) + "-wal").unlink()

            with self.assertRaises(CorpusQueryParityError) as registry_gate:
                run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=output,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=1,
                    compact_peak_bytes=1,
                    reserve_bytes=64 * 1024 * 1024 * 1024,
                    fixture_mode=False,
                    capacity_control_root=root / "capacity-control",
                )
            self.assertEqual(registry_gate.exception.code, "registry_selection_invalid")

            with self.assertRaises(CorpusQueryParityError) as capacity:
                run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=output,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=10**18,
                    compact_peak_bytes=10**18,
                    reserve_bytes=0,
                    page_limit=2,
                    fixture_mode=True,
                    capacity_control_root=root / "capacity-control",
                )
            self.assertEqual(capacity.exception.code, "capacity_blocked")
            self.assertFalse(any(path.name.startswith(".hapa-language-query-parity-") for path in output.iterdir()))

            with self.assertRaises(CorpusQueryParityError) as strategy:
                run_query_production_parity(
                    source_state_root=selected,
                    source_database_path=database,
                    output_root=output,
                    registry_path=registry,
                    acquisition_receipt_path=acquisition,
                    seal_authority_path=seal,
                    baseline_peak_bytes=1,
                    compact_peak_bytes=1,
                    reserve_bytes=0,
                    fixture_mode=True,
                    build_strategy="unregistered-low-peak-variant",
                    capacity_control_root=root / "capacity-control",
                )
            self.assertEqual(strategy.exception.code, "build_strategy_invalid")


if __name__ == "__main__":
    unittest.main()
