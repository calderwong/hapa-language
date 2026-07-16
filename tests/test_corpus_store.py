import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from hapa_language.corpus import (
    CORPUS_APPLICATION_ID,
    CORPUS_DATABASE_NAME,
    CORPUS_SCHEMA_V1,
    CORPUS_SCHEMA_VERSION,
    CORPUS_TRIGGER_V1,
    MAX_QUERY_LIMIT,
    MIGRATION_DIGESTS,
    CorpusError,
    CorpusStore,
    _open_corpus_root,
    stable_id,
    title_identity,
)
from hapa_language.storage import Storage, _open_state_root


def sha(value):
    return hashlib.sha256(value).hexdigest()


def dataset_record(snapshot="fixture:snapshot:v1"):
    return {
        "snapshot_id": snapshot,
        "catalog_id": "fixture:catalog:v1",
        "source_kind": "wikidict_fixture",
        "source_revision": "fixture-revision-1",
        "artifact_manifest_sha256": sha(b"artifact-manifest"),
        "license_identifier": "CC0-1.0",
        "acquisition_status": "verified",
        "extensions": {"x-fixture": True},
    }


def file_record(dataset_id):
    return {
        "dataset_id": dataset_id,
        "artifact_sha256": sha(b"source-file"),
        "source_path": "data/en-it_wiki.txt",
        "artifact_kind": "directed_title_alignment",
        "source_language": "en",
        "target_language": "it",
        "source_revision": "fixture-revision-1",
        "byte_length": 1234,
        "row_count": 3,
        "license_identifier": "CC0-1.0",
    }


def opportunity(index):
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": "opportunity:%04d" % index,
        "source_language": "en" if index % 2 == 0 else "it",
        "target_language": "it" if index % 2 == 0 else "en",
        "source_lexical_sense_id": "sense:%04d:v1" % index,
        "target_realization": "no_evidence",
        "snapshot_ids": ["snapshot:fixture:v1"],
        "signal_ids": ["signal:fixture:%04d" % index],
        "lexical_evidence_ids": [],
        "usage_evidence_ids": [],
        "counterevidence_ids": [],
        "evidence_obligations": ["independent_lexical_and_usage_evidence"],
        "method": "reciprocal_cycle" if index % 3 else "asymmetric_neighborhood",
        "method_version": "fixture-method-v1",
        "truth_status": "mapping_gap_candidate",
        "review_status": "unreviewed",
        "evidence_sha256": sha(("evidence:%d" % index).encode()),
        "lineage_sha256": sha(("lineage:%d" % index).encode()),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {"x-fixture": True},
    }


def create_v1_database(root, *, with_title=True):
    corpus = Path(root) / "corpus"
    corpus.mkdir(mode=0o700)
    path = corpus / CORPUS_DATABASE_NAME
    connection = sqlite3.connect(str(path), isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
        CorpusStore._execute_schema(
            connection, CORPUS_SCHEMA_V1 + "\n" + CORPUS_TRIGGER_V1 + "\n"
        )
        connection.execute(
            "INSERT INTO schema_migrations(version,migration_sha256,schema_sha256) VALUES (?,?,?)",
            (1, MIGRATION_DIGESTS[1], CorpusStore._schema_digest(connection)),
        )
        connection.execute("PRAGMA user_version = 1")
        if with_title:
            identity = title_identity("en", "v1 sentinel")
            connection.execute(
                """
                INSERT INTO titles(
                    title_id,language,display_text,display_utf8,
                    display_sha256,nfc_text,namespace
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (
                    identity["title_id"],
                    identity["language"],
                    identity["display_text"],
                    identity["display_utf8"],
                    identity["display_sha256"],
                    identity["nfc_text"],
                    0,
                ),
            )
        connection.commit()
    finally:
        connection.close()
    return path


class CorpusStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = CorpusStore(self.temporary.name)

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def test_fresh_reopen_migration_permissions_and_complete_schema(self):
        self.assertEqual(stat.S_IMODE(self.store.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
        connection = self.store.connect()
        try:
            self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0], CORPUS_APPLICATION_ID)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], CORPUS_SCHEMA_VERSION)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            migration = connection.execute(
                "SELECT version,migration_sha256,schema_sha256 FROM schema_migrations"
            ).fetchone()
            self.assertEqual(tuple(migration[:2]), (1, MIGRATION_DIGESTS[1]))
            self.assertRegex(migration[2], r"^[0-9a-f]{64}$")
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue(
                {
                    "datasets",
                    "dataset_files",
                    "import_runs",
                    "titles",
                    "title_aliases",
                    "title_observations",
                    "directed_edges",
                    "rejects",
                    "coverage_projections",
                    "coverage_pairs",
                    "opportunities",
                    "opportunity_scores",
                    "opportunity_triage_inputs",
                    "opportunity_current",
                    "projection_metadata",
                    "wikidict_qa_runs",
                    "wikidict_namespace_quarantines",
                    "wikidict_anomaly_facts",
                    "wikidict_reciprocal_disagreements",
                }.issubset(tables)
            )
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            self.assertTrue(
                {
                    "titles_language_display_idx",
                    "title_aliases_language_alias_idx",
                    "edges_pair_source_idx",
                    "edges_source_neighborhood_idx",
                    "edges_target_neighborhood_idx",
                    "opportunities_pair_method_idx",
                    "opportunity_current_pair_score_idx",
                    "opportunity_current_method_score_idx",
                    "opportunity_current_triage_score_idx",
                    "wikidict_qa_runs_import_idx",
                    "wikidict_namespace_quarantines_run_reason_idx",
                    "wikidict_namespace_quarantines_source_order_idx",
                    "wikidict_anomaly_facts_source_order_idx",
                    "wikidict_anomaly_facts_run_row_idx",
                    "wikidict_reciprocal_forward_idx",
                    "wikidict_reciprocal_reverse_idx",
                    "source_rows_namespace_candidate_idx",
                    "source_rows_anomaly_candidate_idx",
                }.issubset(indexes)
            )
        finally:
            connection.close()
        reopened = CorpusStore(self.temporary.name)
        self.assertTrue(reopened.integrity_audit()["ok"])
        reopened.close()

    def test_populated_v1_upgrades_atomically_and_preserves_exact_data(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            path = create_v1_database(root)
            upgraded = CorpusStore(root, activate_storage_optimization=True)
            connection = upgraded.connect()
            try:
                self.assertEqual(
                    connection.execute("PRAGMA user_version").fetchone()[0],
                    CORPUS_SCHEMA_VERSION,
                )
                self.assertEqual(
                    [
                        tuple(row[:2])
                        for row in connection.execute(
                            "SELECT version,migration_sha256 FROM schema_migrations ORDER BY version"
                        )
                    ],
                    sorted(MIGRATION_DIGESTS.items()),
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT display_text FROM titles"
                    ).fetchone()[0],
                    "v1 sentinel",
                )
                self.assertIn(
                    "receipt_json",
                    {
                        row[1]
                        for row in connection.execute(
                            "PRAGMA table_info(opportunity_scores)"
                        )
                    },
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('import_authorities','file_imports','source_rows','wikidict_qa_runs','wikidict_namespace_quarantines','wikidict_anomaly_facts','wikidict_reciprocal_disagreements')"
                    ).fetchone()[0],
                    7,
                )
            finally:
                connection.close()
            self.assertTrue(upgraded.integrity_audit()["ok"])
            upgraded.close()
            self.assertTrue(path.exists())

    def test_v4_duplicate_namespace_lookup_index_migrates_without_data_loss(self):
        sentinel = self.store.put_title("en", "v5 migration sentinel")
        self.store.close()
        connection = sqlite3.connect(str(self.store.path))
        try:
            # Reconstruct the exact v4 terminal schema from the recorded
            # migration chain, including the redundant v3 index.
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
        deferred = CorpusStore(self.temporary.name)
        connection = deferred.connect()
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertIsNotNone(
                connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE name='wikidict_namespace_quarantines_run_row_idx'"
                ).fetchone()
            )
        finally:
            connection.close()
        deferred_audit = deferred.integrity_audit()
        self.assertTrue(deferred_audit["ok"], deferred_audit)
        self.assertEqual(deferred_audit["schema_version_number"], 4)
        self.assertEqual(
            deferred_audit["latest_schema_version_number"], CORPUS_SCHEMA_VERSION
        )
        self.assertTrue(deferred_audit["operator_migration_pending"])
        deferred.close()
        migrated = CorpusStore(
            self.temporary.name, activate_storage_optimization=True
        )
        connection = migrated.connect()
        try:
            indexes = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            self.assertNotIn("wikidict_namespace_quarantines_run_row_idx", indexes)
            self.assertIn(
                "sqlite_autoindex_wikidict_namespace_quarantines_3", indexes
            )
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0],
                CORPUS_SCHEMA_VERSION,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT display_text FROM titles WHERE title_id=?",
                    (sentinel["title_id"],),
                ).fetchone()[0],
                "v5 migration sentinel",
            )
            self.assertEqual(
                connection.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )
        finally:
            connection.close()
            migrated.close()

    def test_v1_upgrade_failure_rolls_back_and_concurrent_upgrade_serializes(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            path = create_v1_database(root)
            before_failure = path.read_bytes()
            original_execute = CorpusStore._execute_schema

            def fail_v2(connection, script):
                if script != CORPUS_SCHEMA_V1 + "\n" + CORPUS_TRIGGER_V1 + "\n":
                    raise CorpusError("synthetic v2 failpoint")
                return original_execute(connection, script)

            with mock.patch.object(
                CorpusStore, "_execute_schema", side_effect=fail_v2
            ):
                with self.assertRaisesRegex(CorpusError, "v2 failpoint"):
                    CorpusStore(root)
            self.assertEqual(path.read_bytes(), before_failure)
            connection = sqlite3.connect(str(path))
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM schema_migrations"
                    ).fetchone()[0],
                    1,
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT name FROM sqlite_master WHERE name='source_rows'"
                    ).fetchone()
                )
                self.assertEqual(
                    connection.execute("SELECT display_text FROM titles").fetchone()[0],
                    "v1 sentinel",
                )
            finally:
                connection.close()

            def open_version(_index):
                store = CorpusStore(
                    root,
                    busy_timeout_ms=10000,
                    activate_storage_optimization=True,
                )
                connection = store.connect()
                try:
                    return connection.execute("PRAGMA user_version").fetchone()[0]
                finally:
                    connection.close()
                    store.close()

            with ThreadPoolExecutor(max_workers=6) as pool:
                versions = list(pool.map(open_version, range(12)))
            self.assertEqual(versions, [CORPUS_SCHEMA_VERSION] * 12)

    def test_tampered_v1_schema_is_refused_before_upgrade(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            path = create_v1_database(root)
            connection = sqlite3.connect(str(path))
            connection.execute("DROP TRIGGER titles_no_update")
            connection.commit()
            connection.close()
            before = path.read_bytes()
            with self.assertRaisesRegex(CorpusError, "schema digest"):
                CorpusStore(root)
            self.assertEqual(path.read_bytes(), before)
            connection = sqlite3.connect(str(path))
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(
                    connection.execute("SELECT display_text FROM titles").fetchone()[0],
                    "v1 sentinel",
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT name FROM sqlite_master WHERE name='source_rows'"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_nonpristine_owned_v0_is_not_adopted(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            corpus = Path(root) / "corpus"
            corpus.mkdir()
            path = corpus / CORPUS_DATABASE_NAME
            connection = sqlite3.connect(str(path))
            connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
            connection.execute("CREATE TABLE foreign_partial(value TEXT)")
            connection.commit()
            connection.close()
            before = path.read_bytes()
            with self.assertRaisesRegex(CorpusError, "schema version"):
                CorpusStore(root)
            self.assertEqual(path.read_bytes(), before)

    def test_exact_unicode_bytes_are_identity_and_aliases_are_derived(self):
        composed = "café"
        decomposed = "cafe\u0301"
        first = self.store.put_title("fr", composed)
        second = self.store.put_title("fr", decomposed)
        self.assertNotEqual(first["title_id"], second["title_id"])
        self.assertNotEqual(first["display_utf8"], second["display_utf8"])
        self.assertEqual(first["nfc_text"], second["nfc_text"])
        self.assertEqual(first["search_alias"], second["search_alias"])
        self.assertEqual(first["title_id"], title_identity("FR", composed)["title_id"])
        connection = self.store.connect()
        try:
            rows = connection.execute(
                "SELECT title_id,display_text,display_utf8,display_sha256,nfc_text FROM titles ORDER BY title_id"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            by_id = {row[0]: row for row in rows}
            self.assertEqual(bytes(by_id[first["title_id"]][2]), composed.encode("utf-8"))
            self.assertEqual(bytes(by_id[second["title_id"]][2]), decomposed.encode("utf-8"))
            aliases = connection.execute(
                "SELECT title_id,alias_kind,alias_text,search_text FROM title_aliases ORDER BY title_id,alias_kind"
            ).fetchall()
            self.assertEqual(len(aliases), 4)
            self.assertEqual({row[3] for row in aliases}, {first["search_alias"]})
        finally:
            connection.close()
        self.assertTrue(self.store.integrity_audit()["ok"])

    def test_import_observation_reject_and_coverage_primitives_are_deterministic(self):
        dataset = self.store.register_dataset(dataset_record())
        source_file = self.store.register_file(file_record(dataset["dataset_id"]))
        title = self.store.put_title("en", "water")
        observation = self.store.put_title_observation(
            {
                "dataset_id": dataset["dataset_id"],
                "file_id": source_file["file_id"],
                "line_number": 1,
                "title_id": title["title_id"],
                "raw_row_sha256": sha(b"water"),
                "eligibility": "eligible_namespace_zero",
                "truth_status": "source_observation",
            }
        )
        reject = self.store.put_reject(
            {
                "dataset_id": dataset["dataset_id"],
                "file_id": source_file["file_id"],
                "line_number": 2,
                "reason_code": "fixture_non_main_namespace",
                "raw_row_sha256": sha(b"Talk:water"),
                "details": {"namespace": "unknown_in_legacy_source"},
            }
        )
        receipt = self.store.record_import_run(
            {
                "dataset_id": dataset["dataset_id"],
                "status": "verified",
                "imported_rows": 1,
                "rejected_rows": 1,
                "receipt": {"fixture": True, "rows": 2},
            }
        )
        coverage = self.store.replace_coverage(
            {
                "dataset_id": dataset["dataset_id"],
                "source_language": "en",
                "target_language": "it",
                "method_version": "fixture-coverage-v1",
                "eligible_rows": 1,
                "quarantined_rows": 1,
                "source_titles": 1,
                "target_titles": 0,
                "coverage_basis_points": 0,
                "pairs": {"eligible": 1, "quarantined": 1},
            }
        )
        self.assertEqual(
            self.store.put_title_observation(
                {
                    "dataset_id": dataset["dataset_id"],
                    "file_id": source_file["file_id"],
                    "line_number": 1,
                    "title_id": title["title_id"],
                    "raw_row_sha256": sha(b"water"),
                    "eligibility": "eligible_namespace_zero",
                    "truth_status": "source_observation",
                }
            ),
            observation,
        )
        self.assertTrue(receipt["receipt_sha256"])
        self.assertTrue(reject["reject_id"])
        self.assertEqual(coverage["pairs"], {"eligible": 1, "quarantined": 1})
        audit = self.store.integrity_audit()
        self.assertTrue(audit["ok"], audit)
        self.assertEqual(audit["counts"]["import_runs"], 1)
        self.assertEqual(audit["counts"]["rejects"], 1)
        self.assertEqual(audit["counts"]["coverage_projections"], 1)

    def test_cross_dataset_file_and_title_language_lineage_fails_closed(self):
        first = self.store.register_dataset(dataset_record("fixture:snapshot:a"))
        second = self.store.register_dataset(dataset_record("fixture:snapshot:b"))
        first_file = self.store.register_file(file_record(first["dataset_id"]))
        second_file_value = file_record(second["dataset_id"])
        second_file_value["source_path"] = "data/en-it_second.txt"
        second_file_value["artifact_sha256"] = sha(b"second-source-file")
        second_file = self.store.register_file(second_file_value)
        english = self.store.put_title("en", "water")
        italian = self.store.put_title("it", "acqua")
        japanese = self.store.put_title("ja", "水")

        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction() as connection:
                connection.execute(
                    """
                    INSERT INTO title_aliases(
                        alias_id,title_id,language,alias_kind,
                        alias_text,alias_nfc,search_text
                    ) VALUES (?,?,?,?,?,?,?)
                    """,
                    (
                        stable_id(
                            "title-alias",
                            english["title_id"],
                            "source_alias",
                            "acqua",
                        ),
                        english["title_id"],
                        "it",
                        "source_alias",
                        "acqua",
                        "acqua",
                        "acqua",
                    ),
                )

        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "outside its source file"
        ):
            self.store.put_title_observation(
                {
                    "dataset_id": first["dataset_id"],
                    "file_id": first_file["file_id"],
                    "line_number": 1,
                    "title_id": japanese["title_id"],
                    "raw_row_sha256": sha("水".encode()),
                    "eligibility": "eligible_namespace_zero",
                    "truth_status": "source_observation",
                }
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put_title_observation(
                {
                    "dataset_id": first["dataset_id"],
                    "file_id": second_file["file_id"],
                    "line_number": 1,
                    "title_id": english["title_id"],
                    "raw_row_sha256": sha(b"water"),
                    "eligibility": "eligible_namespace_zero",
                    "truth_status": "source_observation",
                }
            )

        invalid_edge = {
            "dataset_id": first["dataset_id"],
            "file_id": second_file["file_id"],
            "line_number": 1,
            "source_title_id": english["title_id"],
            "target_title_id": italian["title_id"],
            "source_language": "en",
            "target_language": "it",
            "evidence_kind": "interwiki_title_alignment",
            "eligibility": "eligible_namespace_zero",
            "truth_status": "source_observation",
            "raw_row_sha256": sha(b"water\tacqua"),
        }
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put_edge(invalid_edge)

        invalid_edge["dataset_id"] = first["dataset_id"]
        invalid_edge["file_id"] = first_file["file_id"]
        invalid_edge["source_language"] = "it"
        invalid_edge["target_language"] = "en"
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put_edge(invalid_edge)

        self.assertTrue(self.store.integrity_audit()["ok"])

    def test_triage_cas_and_coverage_identity_cannot_regress_or_drift(self):
        candidate = opportunity(1)
        self.store.put_opportunity(candidate)
        first = {
            "opportunity_id": candidate["opportunity_id"],
            "decision_event_id": "event:triage:1",
            "decision_version": 1,
            "triage_status": "approved_candidate",
            "decision_sha256": sha(b"triage-1"),
        }
        self.assertEqual(self.store.put_triage_input(first), self.store.put_triage_input(first))
        conflicting = dict(first)
        conflicting["triage_status"] = "rejected"
        conflicting["decision_sha256"] = sha(b"conflicting-version-1")
        with self.assertRaisesRegex(CorpusError, "stale or conflicting"):
            self.store.put_triage_input(conflicting)
        skipped = dict(first)
        skipped.update(
            {
                "decision_event_id": "event:triage:3",
                "decision_version": 3,
                "triage_status": "rejected",
                "decision_sha256": sha(b"triage-3"),
                "expected_previous_version": 1,
            }
        )
        with self.assertRaisesRegex(CorpusError, "contiguous"):
            self.store.put_triage_input(skipped)
        second = dict(first)
        second.update(
            {
                "decision_event_id": "event:triage:2",
                "decision_version": 2,
                "triage_status": "bilingual_review_required",
                "decision_sha256": sha(b"triage-2"),
            }
        )
        with self.assertRaisesRegex(CorpusError, "compare-and-set"):
            self.store.put_triage_input(second)
        second["expected_previous_version"] = 1
        stored_second = self.store.put_triage_input(second)
        self.assertEqual(stored_second["decision_version"], 2)
        projection = self.store.rebuild_current_projection()
        self.assertEqual(projection["row_count"], 1)
        connection = self.store.connect()
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT triage_status FROM opportunity_current WHERE opportunity_id=?",
                    (candidate["opportunity_id"],),
                ).fetchone()[0],
                "bilingual_review_required",
            )
        finally:
            connection.close()

        dataset = self.store.register_dataset(dataset_record())
        coverage_value = {
            "dataset_id": dataset["dataset_id"],
            "source_language": "en",
            "target_language": "it",
            "method_version": "fixture-coverage-v1",
            "eligible_rows": 1,
            "quarantined_rows": 0,
            "source_titles": 1,
            "target_titles": 1,
            "coverage_basis_points": 10000,
            "pairs": {"eligible": 1},
        }
        with self.assertRaisesRegex(CorpusError, "stable identity"):
            self.store.replace_coverage(dict(coverage_value, coverage_id="coverage:forged"))
        coverage = self.store.replace_coverage(coverage_value)
        connection = self.store.connect()
        try:
            connection.execute(
                "UPDATE coverage_projections SET projection_sha256=? WHERE coverage_id=?",
                ("0" * 64, coverage["coverage_id"]),
            )
        finally:
            connection.close()
        audit = self.store.integrity_audit()
        self.assertFalse(audit["ok"])
        self.assertIn(
            "coverage_identity_mismatch:" + coverage["coverage_id"], audit["errors"]
        )

    def test_opportunity_and_score_evidence_are_exact_and_projection_staleness_is_visible(self):
        candidate = opportunity(7)
        self.assertEqual(
            self.store.put_opportunity(candidate),
            self.store.put_opportunity(candidate),
        )
        missing_projection = self.store.integrity_audit()
        self.assertFalse(missing_projection["ok"])
        self.assertIn("projection_missing", missing_projection["errors"])
        rewritten = dict(candidate)
        rewritten.update(
            {
                "source_language": "ja",
                "target_language": "ko",
                "source_lexical_sense_id": "sense:rewritten",
                "evidence_sha256": sha(b"rewritten-evidence"),
            }
        )
        with self.assertRaisesRegex(CorpusError, "identity conflicts"):
            self.store.put_opportunity(rewritten)

        score = {
            "opportunity_id": candidate["opportunity_id"],
            "policy_version": "policy:v1",
            "total_basis_points": 7123,
            "uncertainty_basis_points": 987,
            "components": {"evidence_quality": 8000, "review_cost": 2000},
        }
        first_score = self.store.put_score(score)
        self.assertEqual(first_score, self.store.put_score(score))
        conflicting_score = dict(score)
        conflicting_score["total_basis_points"] = 9999
        with self.assertRaisesRegex(CorpusError, "score identity conflicts"):
            self.store.put_score(conflicting_score)

        second_policy = dict(score)
        second_policy.update(
            {
                "policy_version": "policy:v2",
                "total_basis_points": 7333,
                "components": {"evidence_quality": 8200, "review_cost": 1800},
                "expected_current_policy_version": "policy:v1",
            }
        )
        self.assertEqual(self.store.put_score(second_policy)["is_current"], 1)
        self.assertEqual(self.store.put_score(second_policy)["is_current"], 1)
        # A delayed exact evidence retry cannot roll the current pointer back.
        self.assertEqual(self.store.put_score(score)["is_current"], 0)
        connection = self.store.connect()
        try:
            self.assertEqual(
                connection.execute(
                    """
                    SELECT policy_version FROM opportunity_scores
                    WHERE opportunity_id=? AND is_current=1
                    """,
                    (candidate["opportunity_id"],),
                ).fetchone()[0],
                "policy:v2",
            )
        finally:
            connection.close()
        with self.assertRaisesRegex(CorpusError, "compare-and-set"):
            self.store.put_score(dict(score, is_current=True))
        switched_back = dict(
            score,
            is_current=True,
            expected_current_policy_version="policy:v2",
        )
        self.assertEqual(self.store.put_score(switched_back)["is_current"], 1)

        projection = self.store.rebuild_current_projection()
        self.assertEqual(projection["row_count"], 1)
        self.assertTrue(self.store.integrity_audit()["ok"])
        later = opportunity(8)
        self.store.put_opportunity(later)
        stale = self.store.integrity_audit()
        self.assertFalse(stale["ok"])
        self.assertIn("projection_source_stale", stale["errors"])
        self.assertEqual(self.store.rebuild_current_projection()["row_count"], 2)
        self.assertTrue(self.store.integrity_audit()["ok"])

    def test_full_score_receipt_is_canonical_immutable_and_audited(self):
        candidate = opportunity(71)
        self.store.put_opportunity(candidate)
        components = {"evidence_quality": 8100, "review_cost": 1900}
        receipt = {
            "schema_version": "hapa.language.opportunity-value-score.v1",
            "opportunity_id": candidate["opportunity_id"],
            "policy_version": "policy:receipt:v1",
            "total_basis_points": 7222,
            "uncertainty_basis_points": 888,
            "components": components,
            "candidate_only": True,
            "accepted_for_teaching": False,
            "score_sha256": sha(b"full-score-receipt"),
        }
        score = {
            "opportunity_id": candidate["opportunity_id"],
            "policy_version": "policy:receipt:v1",
            "total_basis_points": 7222,
            "uncertainty_basis_points": 888,
            "components": components,
            "receipt": receipt,
        }
        stored = self.store.put_score(score)
        self.assertEqual(json.loads(stored["receipt_json"]), receipt)
        self.assertEqual(self.store.put_score(score), stored)
        changed = dict(receipt, score_sha256=sha(b"changed-full-score-receipt"))
        with self.assertRaisesRegex(CorpusError, "score identity conflicts"):
            self.store.put_score(dict(score, receipt=changed))
        connection = self.store.connect()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE opportunity_scores SET receipt_json='{}' "
                    "WHERE opportunity_id=? AND policy_version=?",
                    (candidate["opportunity_id"], "policy:receipt:v1"),
                )
        finally:
            connection.close()
        self.store.rebuild_current_projection()
        self.assertTrue(self.store.integrity_audit()["ok"])

    def test_malformed_optional_and_nested_values_fail_as_corpus_errors(self):
        invalid_dataset = dataset_record()
        invalid_dataset["extensions"] = 1
        with self.assertRaisesRegex(CorpusError, "extensions must be"):
            self.store.register_dataset(invalid_dataset)
        invalid_utf8 = dataset_record("fixture:snapshot:invalid-utf8")
        invalid_utf8["extensions"] = {"x-invalid": "\ud800"}
        with self.assertRaisesRegex(CorpusError, "valid UTF-8 JSON"):
            self.store.register_dataset(invalid_utf8)
        deeply_nested = {}
        cursor = deeply_nested
        for _index in range(1500):
            cursor["x"] = {}
            cursor = cursor["x"]
        recursive = dataset_record("fixture:snapshot:recursive")
        recursive["extensions"] = deeply_nested
        with self.assertRaisesRegex(CorpusError, "valid UTF-8 JSON"):
            self.store.register_dataset(recursive)
        with self.assertRaises(CorpusError):
            stable_id("fixture", "\ud800")

        dataset = self.store.register_dataset(dataset_record())
        for field, malformed in (("source_language", 0), ("target_language", "")):
            invalid_file = file_record(dataset["dataset_id"])
            invalid_file[field] = malformed
            with self.assertRaisesRegex(CorpusError, field):
                self.store.register_file(invalid_file)
        invalid_file = file_record(dataset["dataset_id"])
        invalid_file["file_id"] = 123
        with self.assertRaisesRegex(CorpusError, "file_id"):
            self.store.register_file(invalid_file)

        with self.assertRaisesRegex(CorpusError, "receipt must be"):
            self.store.record_import_run(
                {
                    "dataset_id": dataset["dataset_id"],
                    "status": "verified",
                    "imported_rows": 0,
                    "rejected_rows": 0,
                    "receipt": 1,
                }
            )
        with self.assertRaisesRegex(CorpusError, "details must be"):
            self.store.put_reject(
                {
                    "dataset_id": dataset["dataset_id"],
                    "reason_code": "fixture",
                    "raw_row_sha256": sha(b"reject"),
                    "details": 1,
                }
            )
        with self.assertRaisesRegex(CorpusError, "pairs must be"):
            self.store.replace_coverage(
                {
                    "dataset_id": dataset["dataset_id"],
                    "source_language": "en",
                    "target_language": "it",
                    "method_version": "v1",
                    "eligible_rows": 0,
                    "quarantined_rows": 0,
                    "source_titles": 0,
                    "target_titles": 0,
                    "coverage_basis_points": 0,
                    "pairs": 1,
                }
            )

        candidate = opportunity(22)
        self.store.put_opportunity(candidate)
        score = {
            "opportunity_id": candidate["opportunity_id"],
            "policy_version": "v1",
            "total_basis_points": 0,
            "uncertainty_basis_points": 10000,
            "components": 1,
        }
        with self.assertRaisesRegex(CorpusError, "components must be"):
            self.store.put_score(score)
        score["components"] = {"fixture": True}
        score["is_current"] = "false"
        with self.assertRaisesRegex(CorpusError, "is_current must be a boolean"):
            self.store.put_score(score)

    def test_bulk_truth_contract_and_cross_language_pair_fail_closed(self):
        dataset = self.store.register_dataset(dataset_record())
        source_file = self.store.register_file(file_record(dataset["dataset_id"]))
        english = self.store.put_title("en", "water")
        italian = self.store.put_title("it", "acqua")
        edge = {
            "dataset_id": dataset["dataset_id"],
            "file_id": source_file["file_id"],
            "line_number": 1,
            "source_title_id": english["title_id"],
            "target_title_id": italian["title_id"],
            "source_language": "en",
            "target_language": "it",
            "evidence_kind": "interwiki_title_alignment",
            "eligibility": "eligible_namespace_zero",
            "truth_status": "source_observation",
            "raw_row_sha256": sha(b"water\tacqua"),
        }
        for field, forbidden in (
            ("evidence_kind", "translation_equivalence"),
            ("eligibility", "made_up"),
            ("truth_status", "lexical_absence_proven"),
        ):
            with self.assertRaisesRegex(CorpusError, "unsupported"):
                self.store.put_edge(dict(edge, **{field: forbidden}))
        with self.assertRaisesRegex(CorpusError, "must remain a source observation"):
            self.store.put_edge(dict(edge, truth_status="coverage_unknown"))

        invalid_opportunity = opportunity(30)
        invalid_opportunity["truth_status"] = "accepted_for_teaching"
        with self.assertRaisesRegex(CorpusError, "opportunity contract rejected"):
            self.store.put_opportunity(invalid_opportunity)
        uncorroborated = opportunity(31)
        uncorroborated.update(
            {
                "truth_status": "lexical_gap_hypothesis",
                "target_realization": "free_paraphrase",
                "evidence_obligations": [],
            }
        )
        with self.assertRaisesRegex(CorpusError, "opportunity contract rejected"):
            self.store.put_opportunity(uncorroborated)
        invalid_id = opportunity(32)
        invalid_id["opportunity_id"] = "bad\x00id"
        with self.assertRaisesRegex(CorpusError, "opportunity_id"):
            self.store.put_opportunity(invalid_id)
        invalid_utf8_id = opportunity(33)
        invalid_utf8_id["source_lexical_sense_id"] = "\ud800"
        with self.assertRaisesRegex(CorpusError, "valid UTF-8"):
            self.store.put_opportunity(invalid_utf8_id)
        with self.assertRaisesRegex(CorpusError, "unsupported fields"):
            self.store.put_opportunity(
                dict(opportunity(35), unexpected_authority="publish")
            )
        uppercase = opportunity(34)
        uppercase["source_language"] = "EN"
        uppercase["target_language"] = "IT"
        stored = self.store.put_opportunity(uppercase)
        self.assertEqual((stored["source_language"], stored["target_language"]), ("en", "it"))
        self.assertEqual(stored, self.store.put_opportunity(dict(uppercase, source_language="en", target_language="it")))

        with self.assertRaisesRegex(CorpusError, "must differ"):
            self.store.replace_coverage(
                {
                    "dataset_id": dataset["dataset_id"],
                    "source_language": "en",
                    "target_language": "en",
                    "method_version": "v1",
                    "eligible_rows": 0,
                    "quarantined_rows": 0,
                    "source_titles": 0,
                    "target_titles": 0,
                    "coverage_basis_points": 0,
                    "pairs": {},
                }
            )

    def test_concurrent_first_open_is_idempotent(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as shared_root:
            workers = 20
            barrier = threading.Barrier(workers)

            def initialize(_index):
                barrier.wait(timeout=10)
                store = CorpusStore(shared_root)
                try:
                    audit = store.integrity_audit()
                    if not audit["ok"]:
                        raise AssertionError(audit)
                    return audit["schema_version_number"]
                finally:
                    store.close()

            with ThreadPoolExecutor(max_workers=workers) as pool:
                versions = list(pool.map(initialize, range(workers)))
            self.assertEqual(versions, [CORPUS_SCHEMA_VERSION] * workers)

    def test_live_database_replacement_fails_closed(self):
        original_identity = self.store._database_identity
        with tempfile.TemporaryDirectory() as other_root:
            replacement = CorpusStore(other_root)
            replacement_path = replacement.path
            replacement_identity = replacement._database_identity
            replacement.close()
            self.assertNotEqual(original_identity, replacement_identity)
            os.replace(replacement_path, self.store.path)
        with self.assertRaisesRegex(CorpusError, "database identity changed"):
            self.store.integrity_audit()

    def test_owner_modes_are_repaired_and_timeout_is_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(CorpusError, "signed 32-bit"):
                CorpusStore(root, busy_timeout_ms=10**1000)

        os.chmod(self.store.path, 0)
        repaired = self.store.connect()
        repaired.close()
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)

        writer = self.store.connect()
        try:
            writer.execute("BEGIN IMMEDIATE")
            sidecars = [
                path
                for path in (
                    Path(str(self.store.path) + "-wal"),
                    Path(str(self.store.path) + "-shm"),
                )
                if path.exists()
            ]
            self.assertTrue(sidecars)
            for path in sidecars:
                os.chmod(path, 0)
            reader = self.store.connect()
            reader.close()
            for path in sidecars:
                if path.exists():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        finally:
            writer.rollback()
            writer.close()

        before = self.store.path.stat()
        reopened = CorpusStore(self.temporary.name)
        connection = reopened.connect()
        connection.close()
        reopened.close()
        after = self.store.path.stat()
        self.assertEqual(
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns),
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
        )

    def test_corpus_root_open_failure_does_not_leak_descriptor(self):
        if not Path("/dev/fd").exists():
            self.skipTest("descriptor inventory is unavailable")
        with tempfile.TemporaryDirectory() as root:
            state_descriptor, _details = _open_state_root(Path(root), create=True)
            try:
                before = len(os.listdir("/dev/fd"))
                with mock.patch(
                    "hapa_language.corpus.os.fchmod",
                    side_effect=PermissionError("fixture"),
                ):
                    with self.assertRaisesRegex(CorpusError, "corpus root is unsafe"):
                        _open_corpus_root(state_descriptor, create=True)
                after = len(os.listdir("/dev/fd"))
                self.assertLessEqual(after, before)
            finally:
                os.close(state_descriptor)

    def test_integrity_audit_caps_error_samples(self):
        titles = []
        for index in range(120):
            titles.append(self.store.put_title("en", "fixture-title-%04d" % index))
        connection = self.store.connect()
        try:
            connection.executemany(
                """
                INSERT INTO title_aliases(
                    alias_id,title_id,language,alias_kind,
                    alias_text,alias_nfc,search_text
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (
                    (
                        stable_id(
                            "title-alias",
                            title["title_id"],
                            "source_alias",
                            "alias-%04d" % index,
                        ),
                        title["title_id"],
                        "en",
                        "source_alias",
                        "alias-%04d" % index,
                        "tampered",
                        "alias-%04d" % index,
                    )
                    for index, title in enumerate(titles)
                ),
            )
        finally:
            connection.close()
        audit = self.store.integrity_audit()
        self.assertFalse(audit["ok"])
        self.assertTrue(audit["errors_truncated"])
        self.assertEqual(len(audit["errors"]), audit["max_error_samples"])
        self.assertGreater(audit["error_count"], len(audit["errors"]))

    def _seed_store(self, store, reverse=False):
        dataset = store.register_dataset(dataset_record())
        source_file = store.register_file(file_record(dataset["dataset_id"]))
        texts = [("en", "water"), ("it", "acqua"), ("en", "home"), ("it", "casa")]
        if reverse:
            texts.reverse()
        titles = {}
        for language, text in texts:
            titles[(language, text)] = store.put_title(language, text)
        edges = [
            (1, "water", "acqua"),
            (2, "home", "casa"),
        ]
        if reverse:
            edges.reverse()
        for line, source, target in edges:
            store.put_edge(
                {
                    "dataset_id": dataset["dataset_id"],
                    "file_id": source_file["file_id"],
                    "line_number": line,
                    "source_title_id": titles[("en", source)]["title_id"],
                    "target_title_id": titles[("it", target)]["title_id"],
                    "source_language": "en",
                    "target_language": "it",
                    "evidence_kind": "interwiki_title_alignment",
                    "eligibility": "eligible_namespace_zero",
                    "truth_status": "source_observation",
                    "raw_row_sha256": sha((source + "\t" + target).encode()),
                }
            )
        order = list(range(12))
        if reverse:
            order.reverse()
        for index in order:
            candidate = opportunity(index)
            store.put_opportunity(candidate)
            store.put_score(
                {
                    "opportunity_id": candidate["opportunity_id"],
                    "policy_version": "fixture-policy-v1",
                    "total_basis_points": (index * 613) % 10001,
                    "uncertainty_basis_points": (index * 271) % 10001,
                    "components": {"fixture": index, "bounded": True},
                }
            )
            if index % 4 == 0:
                store.put_triage_input(
                    {
                        "opportunity_id": candidate["opportunity_id"],
                        "decision_event_id": "event:%04d" % index,
                        "decision_version": 1,
                        "triage_status": "evidence_pending",
                        "decision_sha256": sha(("decision:%d" % index).encode()),
                    }
                )
        return store.rebuild_current_projection()

    def test_insertion_order_and_projection_rebuild_are_deterministic(self):
        first = self._seed_store(self.store)
        first_corpus_digest = self.store.corpus_digest()
        repeated = self.store.rebuild_current_projection()
        self.assertEqual(repeated, first)
        self.assertEqual(self.store.projection_digest(), first["projection_sha256"])
        with tempfile.TemporaryDirectory() as other_root:
            other = CorpusStore(other_root)
            try:
                second = self._seed_store(other, reverse=True)
                self.assertEqual(second, first)
                self.assertEqual(other.corpus_digest(), first_corpus_digest)
            finally:
                other.close()
        connection = self.store.connect()
        try:
            rows = connection.execute(
                "SELECT source_language,target_language,rank_position,score_basis_points,opportunity_id FROM opportunity_current ORDER BY source_language,target_language,rank_position"
            ).fetchall()
            for pair in {tuple(row[:2]) for row in rows}:
                ranks = [row[2] for row in rows if tuple(row[:2]) == pair]
                self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
        finally:
            connection.close()

    def test_query_plans_limits_and_scale_do_not_scan_event_ledgers(self):
        database_root = Path(self.temporary.name) / "database"
        ledger = Storage(self.temporary.name)
        before = {
            path.name: path.read_bytes()
            for path in sorted(database_root.iterdir())
            if path.is_file()
        }
        with self.store.transaction() as connection:
            for index in range(2500):
                self.store.put_title(
                    "en" if index % 2 == 0 else "it",
                    "fixture title %05d" % index,
                    connection=connection,
                )
        after = {
            path.name: path.read_bytes()
            for path in sorted(database_root.iterdir())
            if path.is_file()
        }
        self.assertEqual(after, before)
        self.assertGreater(self.store.path.stat().st_size, 0)
        audit = self.store.query_plan_audit()
        self.assertTrue(audit["ok"], audit)
        self.assertEqual(audit["max_query_limit"], MAX_QUERY_LIMIT)
        self.assertLessEqual(len(self.store.search_titles("en", "fixture", limit=25)), 25)
        for invalid in (0, MAX_QUERY_LIMIT + 1, True):
            with self.assertRaisesRegex(CorpusError, "limit"):
                self.store.search_titles("en", "fixture", limit=invalid)
        # The corpus database remains physically separate from both signed ledgers.
        self.assertNotIn(self.store.path.name, before)
        self.assertEqual(ledger.path("private").parent, database_root.resolve())

    def test_foreign_future_and_corrupt_migration_refuse_without_database_mutation(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            corpus = Path(root) / "corpus"
            corpus.mkdir(mode=0o700)
            path = corpus / CORPUS_DATABASE_NAME
            connection = sqlite3.connect(str(path))
            connection.execute("PRAGMA application_id = 123456")
            connection.execute("CREATE TABLE foreign_truth(value TEXT)")
            connection.commit()
            connection.close()
            before = path.read_bytes()
            with self.assertRaisesRegex(CorpusError, "foreign"):
                CorpusStore(root)
            self.assertEqual(path.read_bytes(), before)

        with tempfile.TemporaryDirectory() as root:
            corpus = Path(root) / "corpus"
            corpus.mkdir(mode=0o700)
            path = corpus / CORPUS_DATABASE_NAME
            foreign = sqlite3.connect(str(path), isolation_level=None)
            try:
                self.assertEqual(
                    str(foreign.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower(),
                    "wal",
                )
                foreign.execute("PRAGMA application_id = 123456")
                foreign.execute("CREATE TABLE foreign_wal_truth(value TEXT)")
                foreign.execute("INSERT INTO foreign_wal_truth VALUES ('sentinel')")
                sidecars = [
                    Path(str(path) + suffix) for suffix in ("-wal", "-shm")
                ]
                self.assertTrue(all(item.exists() for item in sidecars))
                os.chmod(path, 0o644)
                for item in sidecars:
                    os.chmod(item, 0o644)
                before = path.read_bytes()
                before_modes = [stat.S_IMODE(item.stat().st_mode) for item in sidecars]
                with self.assertRaisesRegex(CorpusError, "foreign"):
                    CorpusStore(root)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
                self.assertEqual(
                    [stat.S_IMODE(item.stat().st_mode) for item in sidecars],
                    before_modes,
                )
            finally:
                foreign.close()

        with tempfile.TemporaryDirectory() as root:
            corpus = Path(root) / "corpus"
            corpus.mkdir(mode=0o700)
            path = corpus / CORPUS_DATABASE_NAME
            connection = sqlite3.connect(str(path))
            connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
            connection.execute("PRAGMA user_version = %d" % (CORPUS_SCHEMA_VERSION + 1))
            connection.commit()
            connection.close()
            before = path.read_bytes()
            with self.assertRaisesRegex(CorpusError, "future"):
                CorpusStore(root)
            self.assertEqual(path.read_bytes(), before)

        with tempfile.TemporaryDirectory() as root:
            partial = CorpusStore(root)
            partial.close()
            path = Path(root) / "corpus" / CORPUS_DATABASE_NAME
            connection = sqlite3.connect(str(path))
            connection.execute("DROP TABLE rejects")
            connection.commit()
            connection.close()
            before = path.read_bytes()
            with self.assertRaisesRegex(CorpusError, "schema digest"):
                CorpusStore(root)
            self.assertEqual(path.read_bytes(), before)

        connection = sqlite3.connect(str(self.store.path))
        connection.execute(
            "UPDATE schema_migrations SET migration_sha256=? WHERE version=?",
            ("0" * 64, CORPUS_SCHEMA_VERSION),
        )
        connection.commit()
        connection.close()
        before = self.store.path.read_bytes()
        with self.assertRaisesRegex(CorpusError, "digest"):
            CorpusStore(self.temporary.name)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_failed_migration_rolls_back_to_adoptable_empty_database(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(
                CorpusStore,
                "_execute_schema",
                side_effect=CorpusError("synthetic migration failpoint"),
            ):
                with self.assertRaisesRegex(CorpusError, "failpoint"):
                    CorpusStore(root)
            path = Path(root) / "corpus" / CORPUS_DATABASE_NAME
            connection = sqlite3.connect(str(path))
            try:
                self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0], 0)
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()
            recovered = CorpusStore(root)
            self.assertTrue(recovered.integrity_audit()["ok"])
            recovered.close()

    def test_symlink_fifo_and_hardlink_database_paths_fail_closed(self):
        self.store.close()
        with tempfile.TemporaryDirectory() as parent, tempfile.TemporaryDirectory() as outside:
            state_link = Path(parent) / "state"
            os.symlink(outside, state_link)
            with self.assertRaisesRegex(CorpusError, "state root"):
                CorpusStore(state_link)

        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            os.symlink(outside, Path(root) / "corpus")
            with self.assertRaisesRegex(CorpusError, "corpus root"):
                CorpusStore(root)

        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            corpus = Path(root) / "corpus"
            corpus.mkdir()
            target = Path(outside) / "outside.sqlite3"
            target.write_bytes(b"outside-sentinel")
            os.chmod(target, 0o644)
            os.symlink(target, corpus / CORPUS_DATABASE_NAME)
            before = target.read_bytes()
            mode = stat.S_IMODE(target.stat().st_mode)
            with self.assertRaisesRegex(CorpusError, "database path"):
                CorpusStore(root)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

        with tempfile.TemporaryDirectory() as root:
            corpus = Path(root) / "corpus"
            corpus.mkdir()
            target = Path(root) / "external.sqlite3"
            target.write_bytes(b"hardlink-sentinel")
            os.chmod(target, 0o644)
            os.link(target, corpus / CORPUS_DATABASE_NAME)
            before = target.read_bytes()
            mode = stat.S_IMODE(target.stat().st_mode)
            with self.assertRaisesRegex(CorpusError, "database path"):
                CorpusStore(root)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

        if hasattr(os, "mkfifo"):
            with tempfile.TemporaryDirectory() as root:
                corpus = Path(root) / "corpus"
                corpus.mkdir()
                os.mkfifo(corpus / CORPUS_DATABASE_NAME)
                with self.assertRaisesRegex(CorpusError, "database path"):
                    CorpusStore(root)

    def test_immutable_evidence_and_integrity_tamper_detection(self):
        title = self.store.put_title("ja", "水")
        connection = self.store.connect()
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                connection.execute(
                    "UPDATE titles SET display_text='tampered' WHERE title_id=?",
                    (title["title_id"],),
                )
            connection.execute("DROP TRIGGER titles_no_update")
            connection.execute(
                "UPDATE titles SET display_sha256=? WHERE title_id=?",
                ("0" * 64, title["title_id"]),
            )
        finally:
            connection.close()
        with self.assertRaisesRegex(CorpusError, "schema digest"):
            self.store.integrity_audit()

    def test_stable_identity_is_length_delimited_and_rejects_invalid_input(self):
        self.assertNotEqual(stable_id("fixture", "ab", "c"), stable_id("fixture", "a", "bc"))
        self.assertEqual(stable_id("fixture", "same", 1), stable_id("fixture", "same", 1))
        with self.assertRaises(CorpusError):
            stable_id("fixture", object())
        with self.assertRaises(CorpusError):
            title_identity("e", "valid text")
        with self.assertRaises(CorpusError):
            title_identity("en", "bad\x00text")


if __name__ == "__main__":
    unittest.main()
