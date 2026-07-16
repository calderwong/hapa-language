import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hapa_language.corpus import CorpusStore
from hapa_language.corpus_storage_audit import (
    STORAGE_AUDIT_SCHEMA,
    CorpusStorageAuditError,
    audit_corpus_storage,
    validate_corpus_storage_audit,
)
from hapa_language.events import canonical_json


class CorpusStorageAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = CorpusStore(self.root / "state")
        self.addCleanup(self.store.close)
        self.store.put_title("en", "water")
        self.store.put_title("it", "acqua")
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir()
        (self.artifacts / "one.bin").write_bytes(b"source-one")
        (self.artifacts / "two.bin").write_bytes(b"source-two" * 100)

    def test_receipt_separates_logical_allocated_pages_indexes_and_artifacts(self):
        receipt = audit_corpus_storage(
            self.store.path,
            artifact_root=self.artifacts,
            measured_at="2026-07-16T20:00:00.000Z",
        )
        self.assertEqual(receipt["schema_version"], STORAGE_AUDIT_SCHEMA)
        self.assertEqual(validate_corpus_storage_audit(receipt), receipt)
        database = receipt["database"]
        self.assertFalse(database["path_disclosed"])
        self.assertGreater(database["logical_bytes"], 0)
        self.assertGreaterEqual(database["allocated_bytes"], 0)
        self.assertEqual(
            database["page_accounted_bytes"],
            database["page_size_bytes"] * database["page_count"],
        )
        self.assertIsNone(database["unique_extent_bytes"])
        self.assertIn(
            receipt["sqlite_objects"]["status"], {"measured", "sqlite_dbstat_unavailable"}
        )
        if receipt["sqlite_objects"]["status"] == "measured":
            totals = receipt["sqlite_objects"]["totals_by_type"]
            self.assertGreater(totals["table"]["page_bytes"], 0)
            self.assertGreater(totals["index"]["page_bytes"], 0)
        self.assertEqual(receipt["immutable_artifacts"]["file_count"], 2)
        self.assertEqual(
            receipt["immutable_artifacts"]["logical_bytes"],
            len(b"source-one") + len(b"source-two" * 100),
        )
        self.assertTrue(
            receipt["measurement_truth"][
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership"
            ]
        )

    def test_deterministic_at_fixed_time_and_tamper_detection(self):
        first = audit_corpus_storage(
            self.store.path,
            artifact_root=self.artifacts,
            measured_at="2026-07-16T20:00:00.000Z",
        )
        second = audit_corpus_storage(
            self.store.path,
            artifact_root=self.artifacts,
            measured_at="2026-07-16T20:00:00.000Z",
        )
        self.assertEqual(first, second)
        tampered = json.loads(canonical_json(first))
        tampered["database"]["unique_extent_bytes"] = 1
        with self.assertRaises(CorpusStorageAuditError):
            validate_corpus_storage_audit(tampered)

    def test_rehashed_malformed_receipts_still_fail_closed(self):
        receipt = audit_corpus_storage(
            self.store.path,
            artifact_root=self.artifacts,
            measured_at="2026-07-16T20:00:00.000Z",
        )

        def reseal(value):
            basis = {key: item for key, item in value.items() if key != "receipt_sha256"}
            value["receipt_sha256"] = hashlib.sha256(
                canonical_json(basis).encode("utf-8")
            ).hexdigest()
            return value

        mutations = []
        negative = json.loads(canonical_json(receipt))
        negative["database"]["logical_bytes"] = -1
        mutations.append(negative)
        not_query_only = json.loads(canonical_json(receipt))
        not_query_only["database"]["query_only_verified"] = False
        mutations.append(not_query_only)
        invalid_objects = json.loads(canonical_json(receipt))
        invalid_objects["sqlite_objects"] = "not-accounting"
        mutations.append(invalid_objects)
        invalid_artifacts = json.loads(canonical_json(receipt))
        invalid_artifacts["immutable_artifacts"] = "not-accounting"
        mutations.append(invalid_artifacts)
        false_truth = json.loads(canonical_json(receipt))
        false_truth["measurement_truth"]["logical_bytes_are_file_lengths"] = False
        mutations.append(false_truth)
        negative_amplification = json.loads(canonical_json(receipt))
        negative_amplification[
            "database_to_artifact_logical_amplification_basis_points"
        ] = -1
        mutations.append(negative_amplification)
        for mutation in mutations:
            with self.subTest(field=canonical_json(mutation)[:120]):
                with self.assertRaises(CorpusStorageAuditError):
                    validate_corpus_storage_audit(reseal(mutation))

    def test_real_deferred_open_audit_is_digest_bound_and_non_activating(self):
        path = (
            Path(__file__).resolve().parents[1]
            / "docs"
            / "audits"
            / "2026-07-16-corpus-v4-deferred-open.json"
        )
        receipt = json.loads(path.read_text(encoding="utf-8"))
        basis = {
            key: item for key, item in receipt.items() if key != "receipt_sha256"
        }
        self.assertEqual(
            receipt["receipt_sha256"],
            hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest(),
        )
        self.assertFalse(receipt["paths_disclosed"])
        self.assertEqual(receipt["main_database"]["user_version_after"], 4)
        self.assertTrue(receipt["open_policy"]["operator_migration_deferred"])
        self.assertFalse(receipt["open_policy"]["activation_performed"])
        self.assertTrue(all(receipt["preservation_checks"].values()))
        self.assertFalse(
            receipt["truth_boundary"]["receipt_proves_content_digest_parity"]
        )

    def test_v5_duplicate_index_drop_becomes_reusable_pages_without_row_change(self):
        sentinel = self.store.put_title("en", "storage migration sentinel")
        self.store.close()
        connection = sqlite3.connect(str(self.store.path))
        try:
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
        before = audit_corpus_storage(
            self.store.path,
            measured_at="2026-07-16T20:00:00.000Z",
        )
        duplicate = next(
            item
            for item in before["sqlite_objects"]["objects"]
            if item["name"] == "wikidict_namespace_quarantines_run_row_idx"
        )
        deferred = CorpusStore(self.root / "state")
        deferred.close()
        deferred_receipt = audit_corpus_storage(
            self.store.path,
            measured_at="2026-07-16T20:00:30.000Z",
        )
        self.assertTrue(
            any(
                item["name"] == "wikidict_namespace_quarantines_run_row_idx"
                for item in deferred_receipt["sqlite_objects"]["objects"]
            )
        )
        migrated = CorpusStore(
            self.root / "state", activate_storage_optimization=True
        )
        migrated.close()
        after = audit_corpus_storage(
            self.store.path,
            measured_at="2026-07-16T20:01:00.000Z",
        )
        self.assertFalse(
            any(
                item["name"] == "wikidict_namespace_quarantines_run_row_idx"
                for item in after["sqlite_objects"]["objects"]
            )
        )
        self.assertGreaterEqual(
            after["database"]["freelist_page_count"],
            before["database"]["freelist_page_count"] + duplicate["page_count"],
        )
        self.assertEqual(
            after["database"]["logical_bytes"], before["database"]["logical_bytes"]
        )
        reopened = CorpusStore(self.root / "state")
        connection = reopened.connect()
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT display_text FROM titles WHERE title_id=?",
                    (sentinel["title_id"],),
                ).fetchone()[0],
                "storage migration sentinel",
            )
        finally:
            connection.close()
            reopened.close()

    def test_symlink_database_and_artifact_are_rejected(self):
        database_link = self.root / "corpus-link.sqlite3"
        database_link.symlink_to(self.store.path)
        with self.assertRaisesRegex(CorpusStorageAuditError, "symbolic link"):
            audit_corpus_storage(database_link)
        artifact_link = self.artifacts / "linked.bin"
        artifact_link.symlink_to(self.artifacts / "one.bin")
        with self.assertRaisesRegex(CorpusStorageAuditError, "symbolic link"):
            audit_corpus_storage(self.store.path, artifact_root=self.artifacts)
        artifact_link.unlink()

    def test_foreign_file_and_multi_link_artifact_fail_closed(self):
        foreign = self.root / "foreign.sqlite3"
        foreign.write_bytes(b"not sqlite")
        with self.assertRaisesRegex(CorpusStorageAuditError, "foreign header"):
            audit_corpus_storage(foreign)
        hardlink = self.artifacts / "hardlink.bin"
        os.link(self.artifacts / "one.bin", hardlink)
        with self.assertRaisesRegex(CorpusStorageAuditError, "single-link"):
            audit_corpus_storage(self.store.path, artifact_root=self.artifacts)


if __name__ == "__main__":
    unittest.main()
