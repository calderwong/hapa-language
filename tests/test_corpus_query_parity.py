import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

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
