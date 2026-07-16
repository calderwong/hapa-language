import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hapa_language import corpus_compaction as compaction_module
from hapa_language.corpus import CorpusStore, title_identity
from hapa_language.corpus_compaction import (
    CANDIDATE_NAME,
    RECEIPT_NAME,
    ROLLBACK_NAME,
    CorpusCompactionError,
    cleanup_compaction_session,
    stage_corpus_compaction,
    validate_compaction_receipt,
)
from hapa_language.events import canonical_json
from hapa_language.wikidict_current_refresh import CAPACITY_SCHEMA


FIXED_TIME = "2026-07-16T20:01:00.000Z"
FIXED_MOMENT = datetime(2026, 7, 16, 20, 1, tzinfo=timezone.utc)


class CorpusCompactionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        os.chmod(str(self.root), 0o700)
        self.state = self.root / "state"
        store = CorpusStore(self.state)
        store.put_title("en", "water")
        store.put_title("it", "acqua")
        store.close()
        self.source = self.state / "corpus" / "corpus.sqlite3"
        self._make_v4_source()
        self.staging_a = self.root / "staging-a"
        self.staging_b = self.root / "staging-b"
        self.staging_a.mkdir(mode=0o700)
        self.staging_b.mkdir(mode=0o700)
        self.disk_usage = SimpleNamespace(
            total=10 * 1024**4,
            used=9 * 1024**4,
            free=1024**4,
        )
        self.clock_patch = mock.patch.object(
            compaction_module, "_wall_clock_utc", return_value=FIXED_MOMENT
        )
        self.disk_patch = mock.patch.object(
            compaction_module, "_disk_usage", return_value=self.disk_usage
        )
        self.clock_patch.start()
        self.disk_patch.start()
        self.addCleanup(self.clock_patch.stop)
        self.addCleanup(self.disk_patch.stop)

    def _make_v4_source(self):
        connection = sqlite3.connect(str(self.source))
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.assertEqual(
                connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0],
                "delete",
            )
            connection.execute(
                """CREATE INDEX wikidict_namespace_quarantines_run_row_idx
    ON wikidict_namespace_quarantines (
        qa_run_id, source_row_id, field_role
    )"""
            )
            connection.execute("DELETE FROM schema_migrations WHERE version=5")
            connection.execute("PRAGMA user_version=4")
            connection.commit()
            self.assertEqual(
                CorpusStore._schema_digest(connection),
                connection.execute(
                    "SELECT schema_sha256 FROM schema_migrations WHERE version=4"
                ).fetchone()[0],
            )
        finally:
            connection.close()
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                Path(str(self.source) + suffix).unlink()
            except FileNotFoundError:
                pass

    def _capacity(self, **changes):
        device = self.source.stat().st_dev
        receipt = {
            "schema": CAPACITY_SCHEMA,
            "append_only_observation": True,
            "measured_at": "2026-07-16T20:00:00.000Z",
            "expires_at": "2026-07-16T20:05:00.000Z",
            "filesystem_device": device,
            "volume_total_bytes": 10 * 1024**4,
            "immediately_free_bytes": 1024**4,
            "important_usage_available_bytes": None,
            "estimated_reclaimable_bytes": None,
            "build_peak_bytes": 500 * 1024**3,
            "untouched_reserve_bytes": 1024**3,
            "ok": True,
        }
        receipt.update(changes)
        receipt.pop("receipt_digest", None)
        receipt["receipt_digest"] = hashlib.sha256(
            canonical_json(receipt).encode("utf-8")
        ).hexdigest()
        return receipt

    @staticmethod
    def _reseal(receipt):
        value = json.loads(canonical_json(receipt))
        value.pop("receipt_sha256", None)
        value["receipt_sha256"] = hashlib.sha256(
            canonical_json(value).encode("utf-8")
        ).hexdigest()
        return value

    @staticmethod
    def _identity(path):
        details = path.stat()
        return (
            details.st_dev,
            details.st_ino,
            details.st_size,
            details.st_mtime_ns,
            stat.S_IMODE(details.st_mode),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    @staticmethod
    def _insert_title(connection, text):
        identity = title_identity("en", text)
        connection.execute(
            "INSERT INTO titles(title_id,language,display_text,display_utf8,"
            "display_sha256,nfc_text,namespace) VALUES (?,?,?,?,?,?,0)",
            (
                identity["title_id"],
                identity["language"],
                identity["display_text"],
                identity["display_utf8"],
                identity["display_sha256"],
                identity["nfc_text"],
            ),
        )

    def test_online_stage_is_deterministic_and_never_mutates_source(self):
        before = self._identity(self.source)
        first = stage_corpus_compaction(
            self.source,
            self.staging_a,
            self._capacity(),
        )
        self.assertEqual(self._identity(self.source), before)
        second = stage_corpus_compaction(
            self.source,
            self.staging_b,
            self._capacity(),
        )
        self.assertEqual(first["receipt"], second["receipt"])
        receipt = validate_compaction_receipt(first["receipt"])
        self.assertFalse(receipt["activation"]["executed"])
        self.assertFalse(receipt["workflow"]["production_path_mutated"])
        self.assertTrue(receipt["workflow"]["source_final_logical_probe"])
        self.assertTrue(receipt["rollback"]["retained"])
        self.assertIsNone(receipt["claims"]["apfs_unique_extent_bytes"])
        self.assertTrue(receipt["claims"]["logical_sqlite_state_bound"])
        self.assertEqual(
            [item["phase"] for item in receipt["capacity"]["phase_checks"]],
            list(compaction_module.PHASE_NAMES),
        )
        self.assertEqual(
            receipt["capacity"]["compaction_estimated_peak_bytes"],
            receipt["capacity"]["snapshot_upper_bound_bytes"] * 3
            + receipt["capacity"]["wal_growth_headroom_bytes"],
        )
        self.assertEqual(
            receipt["source"]["logical_state"]["generation_before"],
            receipt["source"]["logical_state"]["generation_after"],
        )
        rollback = Path(first["artifact_paths"]["rollback"])
        candidate = Path(first["artifact_paths"]["candidate"])
        rollback_connection = sqlite3.connect(str(rollback))
        candidate_connection = sqlite3.connect(str(candidate))
        try:
            self.assertEqual(
                rollback_connection.execute("PRAGMA user_version").fetchone()[0], 4
            )
            self.assertEqual(
                candidate_connection.execute("PRAGMA user_version").fetchone()[0], 5
            )
            self.assertIsNotNone(
                rollback_connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' "
                    "AND name='wikidict_namespace_quarantines_run_row_idx'"
                ).fetchone()
            )
            self.assertIsNone(
                candidate_connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' "
                    "AND name='wikidict_namespace_quarantines_run_row_idx'"
                ).fetchone()
            )
            self.assertIsNotNone(
                candidate_connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' "
                    "AND name='sqlite_autoindex_wikidict_namespace_quarantines_3'"
                ).fetchone()
            )
            self.assertEqual(
                rollback_connection.execute(
                    "SELECT language,display_text FROM titles ORDER BY language"
                ).fetchall(),
                candidate_connection.execute(
                    "SELECT language,display_text FROM titles ORDER BY language"
                ).fetchall(),
            )
        finally:
            rollback_connection.close()
            candidate_connection.close()
        self.assertLessEqual(candidate.stat().st_size, rollback.stat().st_size)
        for result in (first, second):
            cleaned = cleanup_compaction_session(
                result["session_directory"], result["receipt"]
            )
            self.assertTrue(cleaned["ok"])
            self.assertFalse(cleaned["source_path_touched"])

    def test_immutable_copy_requires_quiesced_source_and_is_exact(self):
        result = stage_corpus_compaction(
            self.source,
            self.staging_a,
            self._capacity(),
            backup_method="immutable_copy",
        )
        receipt = result["receipt"]
        self.assertEqual(receipt["workflow"]["backup_method"], "immutable_copy")
        self.assertEqual(
            receipt["source"]["sha256"], receipt["artifacts"]["rollback"]["sha256"]
        )
        self.assertEqual(receipt["capacity"]["wal_growth_headroom_bytes"], 0)
        self.assertEqual(
            receipt["capacity"]["compaction_estimated_peak_bytes"],
            receipt["capacity"]["snapshot_upper_bound_bytes"] * 3,
        )
        cleanup_compaction_session(result["session_directory"], receipt)
        Path(str(self.source) + "-wal").write_bytes(b"active")
        with self.assertRaisesRegex(CorpusCompactionError, "no logical WAL"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                backup_method="immutable_copy",
            )
        self.assertEqual(list(self.staging_a.iterdir()), [])

    def test_immutable_copy_tolerates_stable_shm_with_zero_wal_bytes(self):
        keeper = sqlite3.connect(str(self.source), isolation_level=None)
        try:
            self.assertEqual(keeper.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            keeper.execute("PRAGMA wal_autocheckpoint=0")
            self._insert_title(keeper, "checkpointed SHM sentinel")
            checkpoint = keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            self.assertEqual(checkpoint[0], 0)
            wal = Path(str(self.source) + "-wal")
            shm = Path(str(self.source) + "-shm")
            self.assertTrue(wal.exists())
            self.assertEqual(wal.stat().st_size, 0)
            self.assertTrue(shm.exists())
            result = stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                backup_method="immutable_copy",
            )
            receipt = result["receipt"]
            self.assertTrue(
                receipt["source"]["sidecar_custody"]["before"]["shm"]["present"]
            )
            self.assertEqual(receipt["capacity"]["source_wal_bytes"], 0)
            cleanup_compaction_session(result["session_directory"], receipt)
        finally:
            keeper.close()

    def test_capacity_and_paths_fail_closed_before_work(self):
        link = self.root / "source-link.sqlite3"
        link.symlink_to(self.source)
        with self.assertRaisesRegex(CorpusCompactionError, "symbolic-link"):
            stage_corpus_compaction(
                link, self.staging_a, self._capacity()
            )
        with self.assertRaisesRegex(CorpusCompactionError, "one filesystem"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(filesystem_device=self.source.stat().st_dev + 1),
            )
        with self.assertRaisesRegex(CorpusCompactionError, "staged snapshots"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(
                    immediately_free_bytes=1024,
                    untouched_reserve_bytes=1024,
                ),
            )
        expired_now = datetime(2026, 7, 16, 20, 6, tzinfo=timezone.utc)
        with mock.patch.object(
            compaction_module, "_wall_clock_utc", return_value=expired_now
        ):
            with self.assertRaisesRegex(CorpusCompactionError, "backdate"):
                stage_corpus_compaction(
                    self.source,
                    self.staging_a,
                    self._capacity(),
                    completed_at=FIXED_TIME,
                )
            with self.assertRaisesRegex(CorpusCompactionError, "expired"):
                stage_corpus_compaction(
                    self.source,
                    self.staging_a,
                    self._capacity(),
                )
        self.assertEqual(list(self.staging_a.iterdir()), [])

    def test_post_snapshot_failure_removes_entire_session(self):
        with self.assertRaisesRegex(CorpusCompactionError, "row bound"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                maximum_content_rows=1,
            )
        self.assertEqual(list(self.staging_a.iterdir()), [])
        self.assertEqual(
            sqlite3.connect(str(self.source)).execute("PRAGMA user_version").fetchone()[0],
            4,
        )

    def test_phase_capacity_drift_fails_closed_and_removes_session(self):
        before = self._identity(self.source)
        high = self.disk_usage
        low = SimpleNamespace(
            total=high.total,
            used=high.total,
            free=0,
        )
        with mock.patch.object(
            compaction_module, "_disk_usage", side_effect=(high, low)
        ):
            with self.assertRaisesRegex(CorpusCompactionError, "no longer preserves"):
                stage_corpus_compaction(
                    self.source,
                    self.staging_a,
                    self._capacity(),
                )
        self.assertEqual(self._identity(self.source), before)
        self.assertEqual(list(self.staging_a.iterdir()), [])

    def test_staging_root_is_fsynced_for_create_and_retained_linkage(self):
        original = compaction_module._fsync_directory
        with mock.patch.object(
            compaction_module, "_fsync_directory", wraps=original
        ) as fsync:
            result = stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
            )
        root_calls = [
            Path(call.args[0])
            for call in fsync.call_args_list
            if call.args and Path(call.args[0]) == self.staging_a
        ]
        self.assertGreaterEqual(len(root_calls), 2)
        self.assertTrue(
            result["receipt"]["workflow"]["staging_root_fsynced_after_session_create"]
        )
        self.assertTrue(
            result["receipt"]["workflow"]["retained_session_linkage_fsynced"]
        )
        cleanup_compaction_session(result["session_directory"], result["receipt"])

    def test_wal_only_commit_is_detected_by_generation_and_final_snapshot(self):
        writer = sqlite3.connect(str(self.source), isolation_level=None)
        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        self._insert_title(writer, "checkpointed WAL infrastructure sentinel")
        self.assertEqual(writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        main_before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        original_report = compaction_module._database_report
        report_calls = 0

        def report_with_concurrent_commit(*args, **kwargs):
            nonlocal report_calls
            report = original_report(*args, **kwargs)
            report_calls += 1
            if report_calls == 3:
                writer.execute("BEGIN IMMEDIATE")
                self._insert_title(writer, "WAL-only concurrent title")
                writer.execute("COMMIT")
            return report

        try:
            with mock.patch.object(
                compaction_module,
                "_database_report",
                side_effect=report_with_concurrent_commit,
            ):
                with self.assertRaisesRegex(CorpusCompactionError, "main/WAL generation"):
                    stage_corpus_compaction(
                        self.source,
                        self.staging_a,
                        self._capacity(),
                    )
            self.assertEqual(
                hashlib.sha256(self.source.read_bytes()).hexdigest(),
                main_before,
                "the concurrent commit must remain WAL-only during the assertion",
            )
            self.assertGreater(Path(str(self.source) + "-wal").stat().st_size, 0)
            self.assertEqual(list(self.staging_a.iterdir()), [])
        finally:
            writer.close()

    def test_receipt_tampering_and_unknown_cleanup_entries_are_refused(self):
        result = stage_corpus_compaction(
            self.source,
            self.staging_a,
            self._capacity(),
        )
        mutations = []
        negative = json.loads(canonical_json(result["receipt"]))
        negative["capacity"]["source_main_bytes"] = -1
        mutations.append(negative)
        false_live = json.loads(canonical_json(result["receipt"]))
        false_live["capacity"]["live_at_trusted_wall_clock_and_same_volume"] = False
        mutations.append(false_live)
        production_mutated = json.loads(canonical_json(result["receipt"]))
        production_mutated["workflow"]["production_path_mutated"] = True
        mutations.append(production_mutated)
        false_content_parity = json.loads(canonical_json(result["receipt"]))
        false_content_parity["verification"]["content_parity"] = False
        mutations.append(false_content_parity)
        false_phase = json.loads(canonical_json(result["receipt"]))
        false_phase["capacity"]["phase_checks"][0]["passed"] = False
        mutations.append(false_phase)
        activated = json.loads(canonical_json(result["receipt"]))
        activated["activation"]["executed"] = True
        mutations.append(activated)
        false_claim = json.loads(canonical_json(result["receipt"]))
        false_claim["claims"]["production_corpus_mutated"] = True
        mutations.append(false_claim)
        for mutation in mutations:
            with self.subTest(mutation=canonical_json(mutation)[:100]):
                with self.assertRaises(CorpusCompactionError):
                    validate_compaction_receipt(self._reseal(mutation))
        unknown = Path(result["session_directory"]) / "unknown.bin"
        unknown.write_bytes(b"do not delete")
        with self.assertRaisesRegex(CorpusCompactionError, "unknown"):
            cleanup_compaction_session(result["session_directory"], result["receipt"])
        self.assertTrue(unknown.exists())
        unknown.unlink()
        cleaned = cleanup_compaction_session(
            result["session_directory"], result["receipt"]
        )
        self.assertEqual(
            set(cleaned["removed"]), {CANDIDATE_NAME, ROLLBACK_NAME, RECEIPT_NAME}
        )


if __name__ == "__main__":
    unittest.main()
