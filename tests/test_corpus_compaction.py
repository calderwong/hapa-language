import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

from hapa_language.corpus import CorpusStore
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

    def test_online_stage_is_deterministic_and_never_mutates_source(self):
        before = self._identity(self.source)
        first = stage_corpus_compaction(
            self.source,
            self.staging_a,
            self._capacity(),
            completed_at=FIXED_TIME,
        )
        self.assertEqual(self._identity(self.source), before)
        second = stage_corpus_compaction(
            self.source,
            self.staging_b,
            self._capacity(),
            completed_at=FIXED_TIME,
        )
        self.assertEqual(first["receipt"], second["receipt"])
        receipt = validate_compaction_receipt(first["receipt"])
        self.assertFalse(receipt["activation"]["executed"])
        self.assertFalse(receipt["workflow"]["production_path_mutated"])
        self.assertTrue(receipt["rollback"]["retained"])
        self.assertIsNone(receipt["claims"]["apfs_unique_extent_bytes"])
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
            completed_at=FIXED_TIME,
        )
        receipt = result["receipt"]
        self.assertEqual(receipt["workflow"]["backup_method"], "immutable_copy")
        self.assertEqual(
            receipt["source"]["sha256"], receipt["artifacts"]["rollback"]["sha256"]
        )
        cleanup_compaction_session(result["session_directory"], receipt)
        Path(str(self.source) + "-wal").write_bytes(b"active")
        with self.assertRaisesRegex(CorpusCompactionError, "no SQLite sidecars"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                backup_method="immutable_copy",
                completed_at=FIXED_TIME,
            )
        self.assertEqual(list(self.staging_a.iterdir()), [])

    def test_capacity_and_paths_fail_closed_before_work(self):
        link = self.root / "source-link.sqlite3"
        link.symlink_to(self.source)
        with self.assertRaisesRegex(CorpusCompactionError, "symbolic-link"):
            stage_corpus_compaction(
                link, self.staging_a, self._capacity(), completed_at=FIXED_TIME
            )
        with self.assertRaisesRegex(CorpusCompactionError, "one filesystem"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(filesystem_device=self.source.stat().st_dev + 1),
                completed_at=FIXED_TIME,
            )
        with self.assertRaisesRegex(CorpusCompactionError, "three staged files"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(
                    immediately_free_bytes=1024,
                    untouched_reserve_bytes=1024,
                ),
                completed_at=FIXED_TIME,
            )
        with self.assertRaisesRegex(CorpusCompactionError, "expired"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                completed_at="2026-07-16T20:06:00.000Z",
            )
        self.assertEqual(list(self.staging_a.iterdir()), [])

    def test_post_snapshot_failure_removes_entire_session(self):
        with self.assertRaisesRegex(CorpusCompactionError, "row bound"):
            stage_corpus_compaction(
                self.source,
                self.staging_a,
                self._capacity(),
                completed_at=FIXED_TIME,
                maximum_content_rows=1,
            )
        self.assertEqual(list(self.staging_a.iterdir()), [])
        self.assertEqual(
            sqlite3.connect(str(self.source)).execute("PRAGMA user_version").fetchone()[0],
            4,
        )

    def test_receipt_tampering_and_unknown_cleanup_entries_are_refused(self):
        result = stage_corpus_compaction(
            self.source,
            self.staging_a,
            self._capacity(),
            completed_at=FIXED_TIME,
        )
        tampered = json.loads(canonical_json(result["receipt"]))
        tampered["activation"]["executed"] = True
        with self.assertRaisesRegex(CorpusCompactionError, "digest"):
            validate_compaction_receipt(tampered)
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
