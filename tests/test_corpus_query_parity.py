import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hapa_language.corpus import CorpusError, ReadOnlyCorpusStore
from hapa_language.corpus_query_parity import (
    CorpusQueryParityError,
    PARITY_RECEIPT_SCHEMA,
    run_query_production_parity,
)
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


class CorpusQueryParityTests(unittest.TestCase):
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
                )
            self.assertEqual(capacity.exception.code, "capacity_blocked")
            self.assertFalse(any(path.name.startswith(".hapa-language-query-parity-") for path in output.iterdir()))


if __name__ == "__main__":
    unittest.main()
