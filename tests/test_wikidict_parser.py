import hashlib
import inspect
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from hapa_language.corpus import CorpusStore
from hapa_language.storage import Storage
from hapa_language.wikidict_acquisition import (
    CATALOG_SCOPE,
    AcquisitionError,
    WikidictAcquisitionManager,
)
from hapa_language.wikidict_parser import (
    MAX_ROW_BYTES,
    PARSER_VERSION,
    WikidictLegacyImporter,
    WikidictParserError,
    derive_text_forms,
    import_verified_wikidict_legacy,
)
from tests.test_wikidict_acquisition import make_repository


ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "data/wikidict/source-catalog.json").read_text())
PAIR_PATH = "fixture-it/data/en-it_wiki.txt"
WORDLIST_PATH = "fixture-wordlist/data/it-wordlist_wiki.txt"
FIXTURE_CONTRACT = {
    PAIR_PATH: {
        "artifact_id": "fixture:pair:en-it",
        "artifact_kind": "directed_title_alignment",
        "source_language": "en",
        "target_language": "it",
        "language": None,
        "semantic_status": "interwiki_title_alignment_only",
    },
    WORDLIST_PATH: {
        "artifact_id": "fixture:wordlist:it",
        "artifact_kind": "monolingual_title_wordlist",
        "source_language": None,
        "target_language": None,
        "language": "it",
        "semantic_status": "monolingual_title_membership_only",
    },
}


def make_parser_fixture(root, pair_bytes, wordlist_bytes):
    shared_license = b"CC0 1.0 fixture evidence\n"
    first, first_objects = make_repository(
        root,
        "fixture-it",
        {
            "LICENSE": shared_license,
            "README.md": b"fixture pair readme\n",
            "data/en-it_wiki.txt": pair_bytes,
        },
    )
    second, second_objects = make_repository(
        root,
        "fixture-wordlist",
        {
            "LICENSE": shared_license,
            "README.md": b"fixture wordlist readme\n",
            "data/it-wordlist_wiki.txt": wordlist_bytes,
        },
    )
    manifest = WikidictAcquisitionManager.build_fixture_manifest(
        "parser-fixture",
        [first, second],
        first_objects + second_objects,
        ["en", "it"],
    )
    (root / "wikidict-fixture.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def git_blob_oid(value):
    digest = hashlib.sha1(("blob %d\0" % len(value)).encode("ascii"))
    digest.update(value)
    return digest.hexdigest()


class WikidictParserTests(unittest.TestCase):
    def fixture_manager(self, root, pair_bytes, wordlist_bytes=b"uno\ndue\n"):
        fixture = Path(root) / "fixture"
        fixture.mkdir()
        make_parser_fixture(fixture, pair_bytes, wordlist_bytes)
        state = Path(root) / "state"
        manager = WikidictAcquisitionManager(
            state,
            CATALOG,
            fixture_root=fixture,
            minimum_free_bytes=0,
            max_total_bytes=max(
                4 * 1024 * 1024, len(pair_bytes) + len(wordlist_bytes) + 4096
            ),
            max_object_bytes=max(
                2 * 1024 * 1024, len(pair_bytes) + 4096, len(wordlist_bytes) + 4096
            ),
        )
        receipt = manager.acquire_local_fixture()
        return state, manager, receipt

    def assert_full_integrity_waits_for_namespace_qa(self, corpus):
        """A verified parser import is intentionally incomplete until QA closes."""

        audit = corpus.integrity_audit()
        self.assertFalse(audit["ok"], audit)
        self.assertGreaterEqual(audit["error_count"], 1, audit)
        self.assertTrue(
            all(
                error.startswith("wikidict_qa:")
                and error.endswith(":qa_missing_current")
                for error in audit["errors"]
            ),
            audit,
        )

    def test_lossless_directional_import_duplicate_conflict_anomaly_and_query(self):
        decomposed = "cafe\u0301".encode("utf-8")
        embedded_feff = "莫雷諾冰川\ufeff".encode("utf-8")
        pair = b"".join(
            (
                b"same\tstesso\n",
                b"same\tstesso\n",
                b"conflict\tuno\n",
                b"conflict\tuno\n",
                b"conflict\tdue\n",
                b"broken@@@u0026name\trotto\n",
                b"literal&name\tletterale\n",
                "zero\u200bwidth\tzero".encode("utf-8") + b"\n",
                "soft\u00adhyphen\tmorbido".encode("utf-8") + b"\n",
                embedded_feff + b"\tghiacciaio\n",
                decomposed + b"\tcaffe",
            )
        )
        wordlist = b"parola\nparola\n" + decomposed + b"\nfinale"
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(
                root, pair, wordlist
            )
            Storage(state)
            database_root = state / "database"
            ledgers_before = {
                path.name: path.read_bytes()
                for path in database_root.iterdir()
                if path.is_file()
            }
            corpus = CorpusStore(state)
            try:
                importer = WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                )
                receipt = importer.import_job(acquisition["job_id"])
                self.assertEqual(receipt["parser_version"], PARSER_VERSION)
                self.assertEqual(
                    receipt["totals"],
                    {
                        "inventory_files": 6,
                        "data_files": 2,
                        "pair_files": 1,
                        "wordlist_files": 1,
                        "bytes": len(pair) + len(wordlist),
                        "rows": 15,
                        "observation_rows": 10,
                        "duplicate_rows": 2,
                        "conflict_rows": 3,
                        "anomaly_rows": 1,
                        "semantic_quarantine_rows": 4,
                        "titles_written": 0,
                        "directed_edges_written": 0,
                    },
                )
                self.assertEqual(receipt["status"], "verified_with_quarantine")
                self.assertEqual(receipt["legacy_target_repository_gaps"], [])
                self.assertFalse(
                    receipt["lineage_policy"]["namespace_zero_asserted"]
                )
                connection = corpus.connect()
                try:
                    self.assertEqual(
                        connection.execute("SELECT COUNT(*) FROM titles").fetchone()[0],
                        0,
                    )
                    self.assertEqual(
                        connection.execute(
                            "SELECT COUNT(*) FROM directed_edges"
                        ).fetchone()[0],
                        0,
                    )
                    pair_file_id = connection.execute(
                        "SELECT file_id FROM dataset_files WHERE source_path=?",
                        (PAIR_PATH,),
                    ).fetchone()[0]
                    pair_import = connection.execute(
                        """
                        SELECT git_blob_oid,source_path,artifact_id,
                               source_revision,license_identifier,
                               semantic_status,namespace_status
                        FROM file_imports WHERE file_id=?
                        """,
                        (pair_file_id,),
                    ).fetchone()
                    self.assertEqual(pair_import[0], git_blob_oid(pair))
                    self.assertEqual(pair_import[1], PAIR_PATH)
                    self.assertEqual(pair_import[2], "fixture:pair:en-it")
                    self.assertTrue(pair_import[3])
                    self.assertEqual(pair_import[4], "CC0-1.0")
                    self.assertEqual(
                        tuple(pair_import[5:]),
                        ("interwiki_title_alignment_only", "unknown_namespace"),
                    )
                    pair_rows = connection.execute(
                        """
                        SELECT line_number,raw_row_bytes,line_terminated,classification,
                               duplicate_of_line_number,anomaly_status,
                               semantic_eligibility,source_language,target_language
                        FROM source_rows WHERE file_id=? ORDER BY line_number
                        """,
                        (pair_file_id,),
                    ).fetchall()
                finally:
                    connection.close()
                reconstructed = b"".join(
                    bytes(row[1]) + (b"\n" if row[2] else b"")
                    for row in pair_rows
                )
                self.assertEqual(reconstructed, pair)
                self.assertEqual(tuple(pair_rows[0][7:]), ("en", "it"))
                self.assertEqual(pair_rows[1][3], "exact_duplicate")
                self.assertEqual(pair_rows[1][4], 1)
                self.assertEqual(
                    [row[3] for row in pair_rows[2:5]],
                    ["quarantined_source_conflict"] * 3,
                )
                self.assertEqual(pair_rows[3][4], 3)
                self.assertEqual(
                    pair_rows[5][5:7],
                    ("corrupt_placeholder_u0026", "quarantined_corrupt_placeholder"),
                )
                self.assertEqual(pair_rows[6][5], "none")
                self.assertEqual(pair_rows[-1][2], 0)
                self.assertIn("zero\u200bwidth".encode("utf-8"), [bytes(row[1]).split(b"\t", 1)[0] for row in pair_rows])
                self.assertIn("soft\u00adhyphen".encode("utf-8"), [bytes(row[1]).split(b"\t", 1)[0] for row in pair_rows])
                queried = corpus.query_source_rows(pair_file_id, after_line=9, limit=2)
                self.assertEqual(queried[0]["source_forms"]["exact_utf8"], embedded_feff)
                self.assertTrue(queried[0]["source_forms"]["exact_text"].endswith("\ufeff"))
                self.assertEqual(queried[1]["source_forms"]["exact_utf8"], decomposed)
                self.assertNotEqual(
                    queried[1]["source_forms"]["exact_text"],
                    queried[1]["source_forms"]["nfc_text"],
                )
                self.assert_full_integrity_waits_for_namespace_qa(corpus)
                self.assertEqual(importer.import_job(acquisition["job_id"]), receipt)
                self.assertEqual(
                    {
                        path.name: path.read_bytes()
                        for path in database_root.iterdir()
                        if path.is_file()
                    },
                    ledgers_before,
                )
            finally:
                corpus.close()
                manager.close()

    def test_malformed_matrix_rolls_back_the_complete_import(self):
        malformed = {
            "empty_pair": (b"", b"ok\n", "empty_file"),
            "bom": (b"\xef\xbb\xbfsource\ttarget\n", b"ok\n", "utf8_bom"),
            "nul": (b"source\ttar\x00get\n", b"ok\n", "nul_byte"),
            "crlf": (b"source\ttarget\r\n", b"ok\n", "carriage_return"),
            "cr": (b"source\rtarget\n", b"ok\n", "carriage_return"),
            "blank_pair": (b"\n", b"ok\n", "blank_row"),
            "extra_tab": (b"a\tb\tc\n", b"ok\n", "pair_field_count"),
            "missing_tab": (b"source\n", b"ok\n", "pair_field_count"),
            "empty_source": (b"\ttarget\n", b"ok\n", "empty_field"),
            "empty_target": (b"source\t\n", b"ok\n", "empty_field"),
            "invalid_utf8": (b"source\t\xff\n", b"ok\n", "invalid_utf8"),
            "blank_word": (b"source\ttarget\n", b"\n", "blank_row"),
            "word_tab": (b"source\ttarget\n", b"one\ttwo\n", "wordlist_field_count"),
            "overlong": (
                b"a" * MAX_ROW_BYTES + b"\tb\n",
                b"ok\n",
                "row_too_long",
            ),
        }
        for name, (pair, wordlist, code) in malformed.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                state, manager, acquisition = self.fixture_manager(
                    root, pair, wordlist
                )
                corpus = CorpusStore(state)
                try:
                    importer = WikidictLegacyImporter(
                        manager,
                        corpus,
                        _test_fixture_contract=FIXTURE_CONTRACT,
                    )
                    with self.assertRaises(WikidictParserError) as failure:
                        importer.import_job(acquisition["job_id"])
                    self.assertEqual(failure.exception.code, code)
                    self.assertIn(
                        failure.exception.source_path, (PAIR_PATH, WORDLIST_PATH)
                    )
                    self.assertEqual(failure.exception.line_number, 1)
                    connection = corpus.connect()
                    try:
                        for table in (
                            "datasets",
                            "dataset_files",
                            "import_runs",
                            "import_authorities",
                            "file_imports",
                            "source_rows",
                        ):
                            self.assertEqual(
                                connection.execute(
                                    "SELECT COUNT(*) FROM %s" % table
                                ).fetchone()[0],
                                0,
                            )
                    finally:
                        connection.close()
                finally:
                    corpus.close()
                    manager.close()

    def test_exact_one_mib_row_and_small_chunk_boundaries_are_streamed(self):
        source = b"a" * (MAX_ROW_BYTES - 2)
        pair = source + b"\tb\nlast\tultimo"
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(root, pair)
            corpus = CorpusStore(state)
            try:
                importer = WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                )
                with mock.patch(
                    "hapa_language.wikidict_parser.READ_CHUNK_BYTES", 7
                ):
                    receipt = importer.import_job(acquisition["job_id"])
                pair_receipt = next(
                    row for row in receipt["files"] if row["row_format"] == "pair_tsv"
                )
                self.assertEqual(pair_receipt["row_count"], 2)
                self.assertEqual(pair_receipt["byte_length"], len(pair))
                self.assert_full_integrity_waits_for_namespace_qa(corpus)
            finally:
                corpus.close()
                manager.close()

    def test_crash_rollback_retry_concurrency_and_custody_guards(self):
        pair = b"one\tuno\ntwo\tdue\n"
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(root, pair)
            corpus = CorpusStore(state)
            try:
                staging_probe = corpus.connect()
                try:
                    staging_probe.execute("BEGIN IMMEDIATE")
                    WikidictLegacyImporter._create_stage(staging_probe)
                    self.assertTrue(staging_probe.in_transaction)
                    staging_probe.rollback()
                finally:
                    staging_probe.close()

                sentinel = corpus.register_dataset(
                    {
                        "snapshot_id": "fixture:preexisting-snapshot",
                        "catalog_id": "fixture:preexisting-catalog",
                        "source_kind": "fixture_sentinel",
                        "source_revision": "v1",
                        "artifact_manifest_sha256": hashlib.sha256(
                            b"preexisting"
                        ).hexdigest(),
                        "license_identifier": "fixture-private",
                        "acquisition_status": "verified",
                        "extensions": {"sentinel": True},
                    }
                )
                before_crash_digest = corpus.corpus_digest()

                def crash(stage, _details):
                    if stage == "before_commit":
                        raise RuntimeError("synthetic crash")

                crashing = WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                    _fault_hook=crash,
                )
                with self.assertRaisesRegex(RuntimeError, "synthetic crash"):
                    crashing.import_job(acquisition["job_id"])
                connection = corpus.connect()
                try:
                    self.assertEqual(
                        connection.execute(
                            "SELECT snapshot_id FROM datasets WHERE dataset_id=?",
                            (sentinel["dataset_id"],),
                        ).fetchone()[0],
                        "fixture:preexisting-snapshot",
                    )
                    self.assertEqual(
                        connection.execute("SELECT COUNT(*) FROM source_rows").fetchone()[0],
                        0,
                    )
                finally:
                    connection.close()
                self.assertEqual(corpus.corpus_digest(), before_crash_digest)

                barrier = threading.Barrier(2)

                def import_once(_index):
                    local_store = CorpusStore(state, busy_timeout_ms=10000)
                    try:
                        barrier.wait(timeout=10)
                        return WikidictLegacyImporter(
                            manager,
                            local_store,
                            _test_fixture_contract=FIXTURE_CONTRACT,
                        ).import_job(acquisition["job_id"])
                    finally:
                        local_store.close()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    receipts = list(pool.map(import_once, range(2)))
                self.assertEqual(receipts[0], receipts[1])
                self.assert_full_integrity_waits_for_namespace_qa(corpus)

                connection = corpus.connect()
                try:
                    run = connection.execute(
                        "SELECT import_run_id,dataset_id FROM import_runs"
                    ).fetchone()
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(
                        """
                        INSERT INTO datasets(
                            dataset_id,snapshot_id,catalog_id,source_kind,
                            source_revision,artifact_manifest_sha256,
                            license_identifier,acquisition_status,extensions_json
                        ) VALUES (?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            "fixture:other-dataset",
                            "fixture:other-snapshot",
                            "fixture:catalog",
                            "fixture",
                            "v1",
                            "a" * 64,
                            "CC0-1.0",
                            "verified",
                            "{}",
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO import_runs(
                            import_run_id,dataset_id,receipt_sha256,status,
                            imported_rows,rejected_rows,receipt_json
                        ) VALUES (?,?,?,?,?,?,?)
                        """,
                        (
                            "fixture:mismatched-authority-run",
                            run[1],
                            "e" * 64,
                            "verified",
                            0,
                            0,
                            "{}",
                        ),
                    )
                    with self.assertRaises(sqlite3.IntegrityError):
                        connection.execute(
                            """
                            INSERT INTO import_authorities(
                                import_run_id,dataset_id,acquisition_job_id,
                                acquisition_receipt_sha256,snapshot_id,
                                snapshot_manifest_sha256,source_manifest_sha256,
                                parser_version,truth_boundary,import_digest
                            ) VALUES (?,?,?,?,?,?,?,?,?,?)
                            """,
                            (
                                "fixture:mismatched-authority-run",
                                "fixture:other-dataset",
                                "fixture-job",
                                "b" * 64,
                                "fixture:other-snapshot",
                                "a" * 64,
                                "c" * 64,
                                PARSER_VERSION,
                                "interwiki_title_alignment_not_lexical_equivalence",
                                "d" * 64,
                            ),
                        )
                    connection.rollback()
                    self.assertEqual(
                        connection.execute(
                            "SELECT COUNT(*) FROM datasets WHERE dataset_id=?",
                            (run[1],),
                        ).fetchone()[0],
                        1,
                    )
                finally:
                    connection.close()
            finally:
                corpus.close()
                manager.close()

    def test_import_lock_serializes_beyond_sqlite_busy_timeout(self):
        pair = b"one\tuno\ntwo\tdue\n"
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(root, pair)
            first_store = CorpusStore(state, busy_timeout_ms=20)
            second_store = CorpusStore(state, busy_timeout_ms=20)
            entered = threading.Event()
            release = threading.Event()

            def hold_first_row(stage, details):
                if stage == "after_stage_row" and details["line_number"] == 1:
                    entered.set()
                    if not release.wait(timeout=10):
                        raise RuntimeError("test did not release held import")

            first = WikidictLegacyImporter(
                manager,
                first_store,
                _test_fixture_contract=FIXTURE_CONTRACT,
                _fault_hook=hold_first_row,
            )
            second = WikidictLegacyImporter(
                manager,
                second_store,
                _test_fixture_contract=FIXTURE_CONTRACT,
            )
            try:
                marker_target = state / "replaceable-marker-target"
                marker_target.write_text("not the serialization authority\n")
                marker = state / "corpus" / ".wikidict-import.lock"
                marker.write_text("legacy marker\n")
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first_future = pool.submit(first.import_job, acquisition["job_id"])
                    self.assertTrue(entered.wait(timeout=10))
                    marker.unlink()
                    marker.symlink_to(marker_target)
                    second_started = threading.Event()

                    def start_second():
                        second_started.set()
                        return second.import_job(acquisition["job_id"])

                    second_future = pool.submit(
                        start_second
                    )
                    self.assertTrue(second_started.wait(timeout=10))
                    time.sleep(0.1)
                    self.assertFalse(second_future.done())
                    release.set()
                    first_receipt = first_future.result(timeout=10)
                    second_receipt = second_future.result(timeout=10)
                self.assertEqual(first_receipt, second_receipt)
                self.assert_full_integrity_waits_for_namespace_qa(first_store)
            finally:
                release.set()
                second_store.close()
                first_store.close()
                manager.close()

    def test_fresh_reacquisition_keeps_content_identity_but_not_custody_receipt(self):
        pair = b"one\tuno\ntwo\tdue\n"
        wordlist = b"uno\ndue\n"
        with tempfile.TemporaryDirectory() as root:
            fixture = Path(root) / "fixture"
            fixture.mkdir()
            make_parser_fixture(fixture, pair, wordlist)

            def acquire(name, timestamp):
                state = Path(root) / name
                manager = WikidictAcquisitionManager(
                    state,
                    CATALOG,
                    fixture_root=fixture,
                    minimum_free_bytes=0,
                    max_total_bytes=4 * 1024 * 1024,
                    max_object_bytes=2 * 1024 * 1024,
                )
                with mock.patch(
                    "hapa_language.wikidict_acquisition.utc_now",
                    return_value=timestamp,
                ):
                    acquisition = manager.acquire_local_fixture()
                return state, manager, acquisition

            state_a, manager_a, acquisition_a = acquire(
                "state-a", "2026-01-01T00:00:00.000Z"
            )
            state_b, manager_b, acquisition_b = acquire(
                "state-b", "2026-01-02T00:00:00.000Z"
            )
            corpus_a = CorpusStore(state_a)
            corpus_b = CorpusStore(state_b)
            try:
                receipt_a = WikidictLegacyImporter(
                    manager_a,
                    corpus_a,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                ).import_job(acquisition_a["job_id"])
                receipt_b = WikidictLegacyImporter(
                    manager_b,
                    corpus_b,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                ).import_job(acquisition_b["job_id"])
                self.assertNotEqual(
                    acquisition_a["receipt_digest"], acquisition_b["receipt_digest"]
                )
                self.assertNotEqual(receipt_a, receipt_b)
                self.assertEqual(receipt_a["import_digest"], receipt_b["import_digest"])
                self.assertEqual(receipt_a["import_run_id"], receipt_b["import_run_id"])
                self.assertEqual(receipt_a["dataset_id"], receipt_b["dataset_id"])
                self.assertEqual(
                    [row["file_import_id"] for row in receipt_a["files"]],
                    [row["file_import_id"] for row in receipt_b["files"]],
                )
                connection_a = corpus_a.connect()
                connection_b = corpus_b.connect()
                try:
                    rows_a = connection_a.execute(
                        "SELECT source_row_id FROM source_rows ORDER BY source_row_id"
                    ).fetchall()
                    rows_b = connection_b.execute(
                        "SELECT source_row_id FROM source_rows ORDER BY source_row_id"
                    ).fetchall()
                    self.assertEqual(rows_a, rows_b)
                    custody_a = connection_a.execute(
                        "SELECT receipt_sha256 FROM import_runs"
                    ).fetchone()[0]
                    custody_b = connection_b.execute(
                        "SELECT receipt_sha256 FROM import_runs"
                    ).fetchone()[0]
                    self.assertNotEqual(custody_a, custody_b)
                finally:
                    connection_b.close()
                    connection_a.close()
                self.assert_full_integrity_waits_for_namespace_qa(corpus_a)
                self.assert_full_integrity_waits_for_namespace_qa(corpus_b)
            finally:
                corpus_b.close()
                corpus_a.close()
                manager_b.close()
                manager_a.close()

    def test_sealed_catalog_and_exact_verified_receipt_resist_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(
                root, b"one\tuno\n"
            )
            corpus = CorpusStore(state)
            try:
                importer = WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                )
                self.assertFalse(hasattr(importer, "catalog"))
                manager.catalog["artifacts"][0]["source_language"] = "ko"
                with self.assertRaises(WikidictParserError) as invalid_catalog:
                    WikidictLegacyImporter(
                        manager,
                        corpus,
                        _test_fixture_contract=FIXTURE_CONTRACT,
                    )
                self.assertEqual(
                    invalid_catalog.exception.code, "catalog_authority_invalid"
                )
                receipt = importer.import_job(acquisition["job_id"])
                self.assertEqual(receipt["files"][0]["source_language"], "en")

                original_exact_verify = manager._verify_offline_receipt
                loaded = manager._load_job(acquisition["job_id"])
                seen = []

                def capture_exact(job_id, receipt_object):
                    seen.append(receipt_object)
                    return original_exact_verify(job_id, receipt_object)

                with mock.patch.object(
                    manager, "_load_job", side_effect=[loaded, loaded]
                ), mock.patch.object(
                    manager,
                    "_verify_offline_receipt",
                    side_effect=capture_exact,
                ):
                    exact = manager.verified_receipt(acquisition["job_id"])
                self.assertIs(seen[0], loaded)
                self.assertIsNot(exact, loaded)
                self.assertEqual(exact, loaded)

                def swap_after_verification(job_id, receipt_object):
                    result = original_exact_verify(job_id, receipt_object)
                    changed = manager._load_job(job_id)
                    changed["snapshot"]["languages"] = ["xx"]
                    manager._write_job(changed)
                    return result

                with mock.patch.object(
                    manager,
                    "_verify_offline_receipt",
                    side_effect=swap_after_verification,
                ):
                    with self.assertRaises(AcquisitionError) as failure:
                        manager.verified_receipt(acquisition["job_id"])
                self.assertEqual(
                    failure.exception.code, "verified_receipt_unavailable"
                )
            finally:
                corpus.close()
                manager.close()

    def test_production_catalog_direction_authority_is_sealed_at_construction(self):
        with tempfile.TemporaryDirectory() as root:
            state, manager, _acquisition = self.fixture_manager(
                root, b"one\tuno\n"
            )
            corpus = CorpusStore(state)
            try:
                importer = WikidictLegacyImporter(manager, corpus)
                expected = {
                    row["artifact_id"]: (
                        row["source_language"], row["target_language"]
                    )
                    for row in CATALOG["artifacts"]
                    if row["artifact_kind"] == "directed_title_alignment"
                }
                manager.catalog["artifacts"][0]["source_language"] = "ko"
                repositories = [
                    {
                        "repository_id": row["repository_id"],
                        "commit_oid": row["commit_oid"],
                        "tree_oid": row["tree_oid"],
                    }
                    for row in CATALOG["repositories"]
                ]
                inventory = [
                    {
                        "source_path": row["repository_id"]
                        + "/"
                        + row["git_path"],
                        "role": "data",
                        "git_blob_oid": row["git_blob_oid"],
                        "sha256": hashlib.sha256(
                            row["artifact_id"].encode("utf-8")
                        ).hexdigest(),
                        "bytes": 1,
                        "artifact_id": row["artifact_id"],
                    }
                    for row in CATALOG["artifacts"]
                ]
                data_specs, all_specs = importer._data_authorities(
                    {
                        "snapshot": {
                            "scope": CATALOG_SCOPE,
                            "repositories": repositories,
                            "inventory": inventory,
                        }
                    }
                )
                self.assertEqual(len(data_specs), len(CATALOG["artifacts"]))
                self.assertEqual(len(all_specs), len(CATALOG["artifacts"]))
                observed = {
                    row["artifact_id"]: (
                        row["source_language"], row["target_language"]
                    )
                    for row in data_specs
                    if row["artifact_kind"] == "directed_title_alignment"
                }
                self.assertEqual(observed, expected)
            finally:
                corpus.close()
                manager.close()

    def test_integrity_audit_detects_restored_schema_source_row_tamper(self):
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(
                root, b"one\tuno\ntwo\tdue\n"
            )
            corpus = CorpusStore(state)
            try:
                WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                ).import_job(acquisition["job_id"])
                connection = corpus.connect()
                try:
                    trigger_sql = connection.execute(
                        """
                        SELECT sql FROM sqlite_master
                        WHERE type='trigger' AND name='source_rows_no_update'
                        """
                    ).fetchone()[0]
                    row = connection.execute(
                        """
                        SELECT source_row_id,raw_row_bytes FROM source_rows
                        ORDER BY source_row_id LIMIT 1
                        """
                    ).fetchone()
                    mutated = bytearray(row[1])
                    mutated[0] ^= 1
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute("DROP TRIGGER source_rows_no_update")
                    connection.execute(
                        "UPDATE source_rows SET raw_row_bytes=? WHERE source_row_id=?",
                        (bytes(mutated), row[0]),
                    )
                    connection.execute(trigger_sql)
                    connection.commit()
                finally:
                    connection.close()
                audit = corpus.integrity_audit()
                self.assertFalse(audit["ok"])
                self.assertTrue(
                    any(
                        error.startswith("source_row_identity_mismatch:")
                        for error in audit["errors"]
                    ),
                    audit,
                )
                self.assertTrue(
                    any(
                        error.startswith("file_import_closure_mismatch:")
                        for error in audit["errors"]
                    ),
                    audit,
                )
            finally:
                corpus.close()
                manager.close()

    def test_integrity_audit_binds_license_and_readme_inventory_identity(self):
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(
                root, b"one\tuno\n"
            )
            corpus = CorpusStore(state)
            try:
                receipt = WikidictLegacyImporter(
                    manager,
                    corpus,
                    _test_fixture_contract=FIXTURE_CONTRACT,
                ).import_job(acquisition["job_id"])
                self.assertEqual(len(receipt["inventory"]), 6)
                self.assertEqual(
                    sorted(row["role"] for row in receipt["inventory"]),
                    ["data", "data", "license", "license", "readme", "readme"],
                )
                connection = corpus.connect()
                try:
                    trigger_sql = connection.execute(
                        """
                        SELECT sql FROM sqlite_master
                        WHERE type='trigger' AND name='dataset_files_no_update'
                        """
                    ).fetchone()[0]
                    license_file_id = connection.execute(
                        """
                        SELECT file_id FROM dataset_files
                        WHERE artifact_kind='source_license'
                        ORDER BY file_id LIMIT 1
                        """
                    ).fetchone()[0]
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute("DROP TRIGGER dataset_files_no_update")
                    connection.execute(
                        "UPDATE dataset_files SET source_revision=? WHERE file_id=?",
                        ("0" * 40, license_file_id),
                    )
                    connection.execute(trigger_sql)
                    connection.commit()
                finally:
                    connection.close()
                audit = corpus.integrity_audit()
                self.assertFalse(audit["ok"])
                self.assertTrue(
                    any(
                        error.startswith("import_authority_mismatch:")
                        for error in audit["errors"]
                    ),
                    audit,
                )
            finally:
                corpus.close()
                manager.close()

    def test_public_import_rejects_nonrelease_fixture_without_explicit_test_authority(self):
        self.assertEqual(
            tuple(inspect.signature(import_verified_wikidict_legacy).parameters),
            ("acquisition", "corpus", "job_id"),
        )
        self.assertEqual(
            tuple(inspect.signature(WikidictLegacyImporter.import_job).parameters),
            ("self", "job_id"),
        )
        with tempfile.TemporaryDirectory() as root:
            state, manager, acquisition = self.fixture_manager(
                root, b"one\tuno\n"
            )
            corpus = CorpusStore(state)
            try:
                with self.assertRaises(WikidictParserError) as failure:
                    WikidictLegacyImporter(manager, corpus).import_job(
                        acquisition["job_id"]
                    )
                self.assertEqual(failure.exception.code, "source_scope_unsupported")
                self.assertEqual(
                    derive_text_forms("cafe\u0301".encode("utf-8"))["nfc_text"],
                    "café",
                )
            finally:
                corpus.close()
                manager.close()


if __name__ == "__main__":
    unittest.main()
