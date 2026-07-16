import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from hapa_language.corpus import (
    CORPUS_APPLICATION_ID,
    CORPUS_DATABASE_NAME,
    CORPUS_SCHEMA_V1,
    CORPUS_SCHEMA_V2,
    CORPUS_SCHEMA_VERSION,
    CORPUS_TRIGGER_V1,
    MIGRATION_DIGESTS,
    CorpusStore,
    title_identity,
)
from hapa_language.storage import Storage
from hapa_language.wikidict_acquisition import WikidictAcquisitionManager
from hapa_language.wikidict_parser import (
    PARSER_VERSION,
    WikidictLegacyImporter,
)
from hapa_language.wikidict_qa import (
    CORRUPT_PLACEHOLDER,
    PREFIX_REGISTRY_SHA256,
    QA_POLICY_VERSION,
    QA_RECEIPT_SCHEMA,
    WikidictNamespaceQA,
    WikidictQAError,
    _FACT_TABLES,
    _PROTECTED_MAIN_TABLES,
    _facts_digest,
    classify_legacy_title,
    exact_prefix_registry,
    numeric_namespace_gate,
)
from hapa_language.events import canonical_json
from tests.test_wikidict_acquisition import make_repository
from tests.test_wikidict_parser import CATALOG


PAIR_FORWARD_PATH = "fixture-it/data/en-it_wiki.txt"
PAIR_REVERSE_PATH = "fixture-en/data/it-en_wiki.txt"
WORDLIST_PATH = "fixture-wordlist/data/it-wordlist_wiki.txt"
QA_FIXTURE_CONTRACT = {
    PAIR_FORWARD_PATH: {
        "artifact_id": "fixture:pair:en-it",
        "artifact_kind": "directed_title_alignment",
        "source_language": "en",
        "target_language": "it",
        "language": None,
        "semantic_status": "interwiki_title_alignment_only",
    },
    PAIR_REVERSE_PATH: {
        "artifact_id": "fixture:pair:it-en",
        "artifact_kind": "directed_title_alignment",
        "source_language": "it",
        "target_language": "en",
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


def sha(value):
    return hashlib.sha256(value).hexdigest()


def make_qa_fixture(root, forward, reverse, wordlist):
    license_bytes = b"CC0 1.0 fixture evidence\n"
    repositories = []
    objects = []
    for repository_id, data_path, data in (
        ("fixture-it", "data/en-it_wiki.txt", forward),
        ("fixture-en", "data/it-en_wiki.txt", reverse),
        ("fixture-wordlist", "data/it-wordlist_wiki.txt", wordlist),
    ):
        repository, repository_objects = make_repository(
            root,
            repository_id,
            {
                "LICENSE": license_bytes,
                "README.md": (repository_id + " readme\n").encode("utf-8"),
                data_path: data,
            },
        )
        repositories.append(repository)
        objects.extend(repository_objects)
    manifest = WikidictAcquisitionManager.build_fixture_manifest(
        "namespace-qa-fixture", repositories, objects, ["en", "it"]
    )
    (root / "wikidict-fixture.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def create_v2_database(root):
    corpus_root = Path(root) / "corpus"
    corpus_root.mkdir(mode=0o700)
    path = corpus_root / CORPUS_DATABASE_NAME
    connection = sqlite3.connect(str(path), isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("PRAGMA application_id = %d" % CORPUS_APPLICATION_ID)
        CorpusStore._execute_schema(
            connection, CORPUS_SCHEMA_V1 + "\n" + CORPUS_TRIGGER_V1 + "\n"
        )
        connection.execute(
            """
            INSERT INTO schema_migrations(
                version,migration_sha256,schema_sha256
            ) VALUES (?,?,?)
            """,
            (1, MIGRATION_DIGESTS[1], CorpusStore._schema_digest(connection)),
        )
        CorpusStore._execute_schema(connection, CORPUS_SCHEMA_V2 + "\n")
        connection.execute(
            """
            INSERT INTO schema_migrations(
                version,migration_sha256,schema_sha256
            ) VALUES (?,?,?)
            """,
            (2, MIGRATION_DIGESTS[2], CorpusStore._schema_digest(connection)),
        )
        connection.execute("PRAGMA user_version = 2")
        identity = title_identity("en", "populated v2 sentinel")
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


class WikidictNamespaceQATests(unittest.TestCase):
    def import_fixture(self, root, forward=None, reverse=None, wordlist=None):
        if forward is None:
            forward = b"".join(
                (
                    b"water\tacqua\n",
                    b"cat\tgatto\n",
                    b"Category:Science\tCategoria:Scienza\n",
                    b"category:lower\tbasso\n",
                    b"broken@@@u0026@@@u0026x\trotto\n",
                    b"conflict\tuno\n",
                    b"conflict\tdue\n",
                )
            )
        if reverse is None:
            reverse = b"acqua\taqua\ngatto\tcat\n"
        if wordlist is None:
            wordlist = b"parola\nCategoria:Arte\n"
        fixture = Path(root) / "fixture"
        fixture.mkdir()
        make_qa_fixture(fixture, forward, reverse, wordlist)
        state = Path(root) / "state"
        manager = WikidictAcquisitionManager(
            state,
            CATALOG,
            fixture_root=fixture,
            minimum_free_bytes=0,
            max_total_bytes=max(
                4 * 1024 * 1024,
                2 * (len(forward) + len(reverse) + len(wordlist)) + 4096,
            ),
            max_object_bytes=max(
                2 * 1024 * 1024,
                len(forward) + 4096,
                len(reverse) + 4096,
                len(wordlist) + 4096,
            ),
        )
        acquisition = manager.acquire_local_fixture()
        corpus = CorpusStore(state)
        receipt = WikidictLegacyImporter(
            manager,
            corpus,
            _test_fixture_contract=QA_FIXTURE_CONTRACT,
        ).import_job(acquisition["job_id"])
        return state, manager, corpus, receipt

    def test_exact_prefix_classifier_never_guesses_or_normalizes(self):
        known = classify_legacy_title("en", b"Category:Water")
        self.assertEqual(
            known["reason_code"], "known_non_main_namespace_prefix"
        )
        self.assertEqual(known["exact_prefix_utf8"], b"Category")
        self.assertTrue(known["quarantined"])

        for exact in (
            b"category:Water",
            b" Category:Water",
            b"Category_:Water",
            "Cate\u0301gory:Water".encode("utf-8"),
        ):
            with self.subTest(exact=exact):
                result = classify_legacy_title("en", exact)
                self.assertEqual(result["reason_code"], "unknown_colon_prefix")
                self.assertEqual(
                    result["exact_prefix_utf8"], exact.split(b":", 1)[0]
                )
                self.assertFalse(result["discovery_eligible"])

        fullwidth_colon = classify_legacy_title(
            "it", "Categoria：Scienza".encode("utf-8")
        )
        self.assertEqual(fullwidth_colon["namespace_status"], "unknown_namespace")
        self.assertFalse(fullwidth_colon["quarantined"])
        self.assertFalse(fullwidth_colon["namespace_stage_eligible"])
        self.assertEqual(
            classify_legacy_title("it", "Categoria:Scienza".encode("utf-8"))[
                "namespace_family"
            ],
            "category",
        )

        registry = exact_prefix_registry()
        registry["entries"].clear()
        self.assertTrue(exact_prefix_registry()["entries"])
        self.assertRegex(PREFIX_REGISTRY_SHA256, r"^[0-9a-f]{64}$")

    def test_japanese_localized_category_prefix_is_exact(self):
        exact = classify_legacy_title("ja", "カテゴリ:科学".encode("utf-8"))
        self.assertEqual(exact["namespace_family"], "category")
        self.assertEqual(exact["exact_prefix_utf8"], "カテゴリ".encode("utf-8"))
        self.assertEqual(
            classify_legacy_title("ja", " カテゴリ:科学".encode("utf-8"))[
                "reason_code"
            ],
            "unknown_colon_prefix",
        )

    def test_chinese_localized_category_prefixes_are_exact(self):
        simplified = classify_legacy_title("zh", "分类:科学".encode("utf-8"))
        traditional = classify_legacy_title("zh", "分類:科學".encode("utf-8"))
        self.assertEqual(simplified["namespace_family"], "category")
        self.assertEqual(traditional["namespace_family"], "category_traditional")
        self.assertEqual(
            classify_legacy_title("zh", "分类 :科学".encode("utf-8"))[
                "reason_code"
            ],
            "unknown_colon_prefix",
        )

    def test_vietnamese_localized_category_prefix_is_exact(self):
        exact = classify_legacy_title("vi", "Thể loại:Khoa học".encode("utf-8"))
        self.assertEqual(exact["namespace_family"], "category")
        self.assertEqual(
            classify_legacy_title("vi", "thể loại:Khoa học".encode("utf-8"))[
                "reason_code"
            ],
            "unknown_colon_prefix",
        )

    def test_korean_localized_category_prefix_is_exact(self):
        exact = classify_legacy_title("ko", "분류:과학".encode("utf-8"))
        self.assertEqual(exact["namespace_family"], "category")
        fullwidth = classify_legacy_title("ko", "분류：과학".encode("utf-8"))
        self.assertEqual(fullwidth["namespace_status"], "unknown_namespace")

    def test_modern_numeric_namespace_requires_explicit_zero_and_is_not_a_card_gate(self):
        namespace_zero = numeric_namespace_gate(0)
        self.assertEqual(
            namespace_zero["namespace_status"], "classified_namespace_zero"
        )
        self.assertTrue(namespace_zero["namespace_stage_eligible"])
        self.assertTrue(namespace_zero["requires_remaining_qa"])
        self.assertFalse(namespace_zero["discovery_eligible"])
        self.assertFalse(namespace_zero["gap_job_eligible"])
        self.assertFalse(namespace_zero["card_job_eligible"])

        for value in (1, 2, 14):
            with self.subTest(namespace=value):
                result = numeric_namespace_gate(value)
                self.assertFalse(result["namespace_stage_eligible"])
                self.assertEqual(
                    result["namespace_status"],
                    "quarantined_non_main_numeric_namespace",
                )
        for invalid in (None, True, False, "0", -1):
            with self.subTest(invalid=invalid):
                with self.assertRaises(WikidictQAError) as failure:
                    numeric_namespace_gate(invalid)
                self.assertEqual(failure.exception.code, "numeric_namespace_required")

    def test_append_only_qa_reports_all_classes_and_never_writes_jobs(self):
        with tempfile.TemporaryDirectory() as root:
            state, manager, corpus, imported = self.import_fixture(root)
            try:
                Storage(state)
                learner_database = state / "database"
                learner_before = {
                    path.name: path.read_bytes()
                    for path in learner_database.iterdir()
                    if path.is_file()
                }
                connection = corpus.connect()
                try:
                    corpus_before = {
                        table: int(
                            connection.execute(
                                "SELECT COUNT(*) FROM %s" % table
                            ).fetchone()[0]
                        )
                        for table in _PROTECTED_MAIN_TABLES
                    }
                    raw_before = [
                        tuple(row)
                        for row in connection.execute(
                            """
                            SELECT source_row_id,raw_row_bytes
                            FROM source_rows ORDER BY source_row_id
                            """
                        )
                    ]
                finally:
                    connection.close()

                qa = WikidictNamespaceQA(corpus)
                pending = qa.integrity_audit()
                self.assertFalse(pending["ok"], pending)
                self.assertEqual(pending["status"], "incomplete")
                self.assertEqual(pending["counts"]["missing_current_qa"], 1)
                self.assertTrue(
                    pending["errors"][0].endswith(":qa_missing_current"), pending
                )
                corpus_pending = corpus.integrity_audit()
                self.assertFalse(corpus_pending["ok"], corpus_pending)
                self.assertTrue(
                    any(
                        error.startswith("wikidict_qa:")
                        and error.endswith(":qa_missing_current")
                        for error in corpus_pending["errors"]
                    ),
                    corpus_pending,
                )
                receipt = qa.run_legacy(imported["import_run_id"])
                counts = receipt["counts"]
                self.assertEqual(
                    counts,
                    {
                        "physical_rows": 11,
                        "classified_namespace_zero_rows": 0,
                        "namespace_quarantined_rows": 3,
                        "known_non_main_namespace_rows": 2,
                        "unknown_colon_prefix_rows": 1,
                        "unknown_namespace_rows": 8,
                        "quarantined_rows": 8,
                        "namespace_fact_count": 4,
                        "anomaly_fact_count": 1,
                        "anomaly_rows": 1,
                        "anomaly_occurrences": 2,
                        "reciprocal_disagreement_count": 1,
                        "reciprocal_member_rows": 2,
                        "discovery_eligible_rows": 0,
                        "gap_job_eligible_rows": 0,
                        "card_job_eligible_rows": 0,
                    },
                )
                self.assertEqual(receipt["policy"]["normalization"], "none")
                self.assertEqual(receipt["policy"]["auto_repair"], "none")
                self.assertEqual(
                    set(receipt),
                    {
                        "schema_version",
                        "qa_run_id",
                        "status",
                        "source",
                        "policy",
                        "counts",
                        "facts_sha256",
                        "output_deltas",
                        "limitations",
                    },
                )
                self.assertEqual(receipt["schema_version"], QA_RECEIPT_SCHEMA)
                self.assertEqual(receipt["status"], "verified_with_quarantine")
                self.assertEqual(
                    set(receipt["source"]),
                    {
                        "import_run_id",
                        "dataset_id",
                        "import_digest",
                        "parser_version",
                        "truth_boundary",
                    },
                )
                self.assertEqual(
                    receipt["source"]["truth_boundary"],
                    "interwiki_title_alignment_not_lexical_equivalence",
                )
                self.assertEqual(
                    set(receipt["policy"]),
                    {
                        "policy_version",
                        "prefix_registry_version",
                        "prefix_registry_sha256",
                        "legacy_numeric_namespace",
                        "modern_numeric_namespace",
                        "prefix_matching",
                        "normalization",
                        "case_folding",
                        "trimming",
                        "translation",
                        "space_underscore_substitution",
                        "auto_repair",
                    },
                )
                self.assertEqual(
                    set(receipt["output_deltas"]), set(_PROTECTED_MAIN_TABLES)
                )
                self.assertEqual(
                    set(receipt["output_deltas"].values()), {0}
                )
                self.assertEqual(
                    receipt["limitations"],
                    [
                        "legacy rows have no numeric namespace and remain discovery-ineligible",
                        "prefix classification does not establish namespace zero",
                        "title alignments are not lexical equivalence",
                        "QA facts do not create titles, edges, opportunities, Cards, or ledgers",
                    ],
                )
                self.assertEqual(
                    qa.run_legacy(imported["import_run_id"]), receipt
                )

                audit = qa.integrity_audit(receipt["qa_run_id"])
                self.assertTrue(audit["ok"], audit)
                self.assertEqual(
                    audit["counts"],
                    {
                        "verified_imports": 1,
                        "current_qa_receipts": 1,
                        "missing_current_qa": 0,
                        "stale_qa_receipts": 0,
                        "namespace_facts": 4,
                        "anomaly_facts": 1,
                        "reciprocal_disagreements": 1,
                    },
                )
                self.assertEqual(audit["status"], "complete")
                self.assertEqual(
                    audit["integrity_tier"], "full_source_rederivation"
                )
                fast_audit = qa.receipt_audit(receipt["qa_run_id"])
                self.assertTrue(fast_audit["ok"], fast_audit)
                self.assertEqual(fast_audit["integrity_tier"], "receipt_closure")
                report = qa.get_report(receipt["qa_run_id"])
                self.assertTrue(report["ok"])
                self.assertEqual(report["counts"], counts)
                self.assertEqual(report["integrity_tier"], "receipt_closure")

                namespace_facts = qa.query_namespace_quarantines(
                    receipt["qa_run_id"], limit=50
                )
                anomaly_facts = qa.query_anomaly_facts(
                    receipt["qa_run_id"], limit=50
                )
                reciprocal_facts = qa.query_reciprocal_disagreements(
                    receipt["qa_run_id"], limit=50
                )
                source_conflicts = qa.query_source_conflicts(
                    receipt["qa_run_id"], limit=50
                )
                self.assertEqual(len(namespace_facts), 4)
                self.assertEqual(len(anomaly_facts), 1)
                self.assertEqual(len(reciprocal_facts), 1)
                self.assertEqual(len(source_conflicts), 2)
                reasons = (
                    namespace_facts
                    + anomaly_facts
                    + reciprocal_facts
                    + source_conflicts
                )
                self.assertEqual(
                    {row["reason_code"] for row in reasons},
                    {
                        "known_non_main_namespace_prefix",
                        "unknown_colon_prefix",
                        "corrupt_placeholder_u0026",
                        "within_file_source_target_conflict",
                        "reciprocal_target_disagreement",
                    },
                )
                self.assertEqual(
                    sum(
                        row["reason_code"] == "reciprocal_target_disagreement"
                        for row in reasons
                    ),
                    1,
                )
                marker = next(
                    row
                    for row in reasons
                    if row["reason_code"] == "corrupt_placeholder_u0026"
                )
                self.assertEqual(marker["raw_row_bytes"].count(CORRUPT_PLACEHOLDER), 2)
                self.assertIn(CORRUPT_PLACEHOLDER, marker["source_text_utf8"])
                self.assertTrue(
                    all(
                        not row["discovery_eligible"]
                        and not row["gap_job_eligible"]
                        and not row["card_job_eligible"]
                        for row in reasons
                    )
                )
                first_page = qa.query_namespace_quarantines(
                    receipt["qa_run_id"], limit=1
                )
                first_cursor = first_page[-1]["cursor"]
                second_page = qa.query_namespace_quarantines(
                    receipt["qa_run_id"],
                    after_file_import_id=first_cursor["file_import_id"],
                    after_line_number=first_cursor["line_number"],
                    after_fact_ordinal=first_cursor["fact_ordinal"],
                    limit=1,
                )
                self.assertNotEqual(first_page[0]["fact_id"], second_page[0]["fact_id"])
                source_keys = [
                    (
                        row["cursor"]["file_import_id"],
                        row["cursor"]["line_number"],
                        row["cursor"]["fact_ordinal"],
                    )
                    for row in namespace_facts
                ]
                self.assertEqual(source_keys, sorted(source_keys))
                unknown = qa.query_unknown_namespace(
                    receipt["qa_run_id"], limit=50
                )
                self.assertEqual(len(unknown), counts["unknown_namespace_rows"])
                self.assertEqual(
                    {row["reason_code"] for row in unknown},
                    {"numeric_namespace_absent"},
                )

                gates = qa.query_legacy_gate(receipt["qa_run_id"], limit=50)
                self.assertEqual(len(gates), counts["physical_rows"])
                self.assertEqual(
                    {row["numeric_namespace"] for row in gates}, {None}
                )
                self.assertEqual(
                    {
                        (
                            row["discovery_eligible"],
                            row["gap_job_eligible"],
                            row["card_job_eligible"],
                        )
                        for row in gates
                    },
                    {(0, 0, 0)},
                )
                plan_audit = qa.query_plan_audit()
                self.assertTrue(plan_audit["ok"], plan_audit)
                self.assertTrue(
                    all(
                        not plan["uses_temp_btree"]
                        for plan in plan_audit["plans"].values()
                        if plan["temp_btree_forbidden"]
                    ),
                    plan_audit,
                )

                connection = corpus.connect()
                try:
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                        connection.execute(
                            "UPDATE wikidict_qa_runs SET status='verified_with_quarantine'"
                        )
                    with self.assertRaisesRegex(
                        sqlite3.IntegrityError, "terminal receipt"
                    ):
                        connection.execute(
                            """
                            INSERT INTO wikidict_namespace_quarantines(
                                namespace_quarantine_id,qa_run_id,fact_ordinal,
                                source_row_id,file_import_id,line_number,
                                field_role,language,
                                title_utf8_sha256,exact_prefix_utf8,reason_code,
                                namespace_family,repair_status,
                                discovery_eligible,gap_job_eligible,
                                card_job_eligible
                            )
                            SELECT ?,qa_run_id,namespace_fact_count+1,
                                   source_row.source_row_id,
                                   source_row.file_import_id,source_row.line_number,
                                   'source','en',?,X'58','unknown_colon_prefix',
                                   NULL,'retained_exact_no_prefix_stripping',0,0,0
                            FROM wikidict_qa_runs
                            JOIN source_rows AS source_row
                              ON source_row.source_row_id=?
                            WHERE qa_run_id=?
                            """,
                            (
                                "fixture:extra-namespace-fact",
                                sha(b"X:title"),
                                raw_before[0][0],
                                receipt["qa_run_id"],
                            ),
                        )
                    corpus_after = {
                        table: int(
                            connection.execute(
                                "SELECT COUNT(*) FROM %s" % table
                            ).fetchone()[0]
                        )
                        for table in corpus_before
                    }
                    raw_after = [
                        tuple(row)
                        for row in connection.execute(
                            """
                            SELECT source_row_id,raw_row_bytes
                            FROM source_rows ORDER BY source_row_id
                            """
                        )
                    ]
                finally:
                    connection.close()
                self.assertEqual(corpus_after, corpus_before)
                self.assertEqual(raw_after, raw_before)
                self.assertEqual(
                    {
                        path.name: path.read_bytes()
                        for path in learner_database.iterdir()
                        if path.is_file()
                    },
                    learner_before,
                )
                self.assertTrue(corpus.integrity_audit()["ok"])
            finally:
                corpus.close()
                manager.close()

    def test_restored_trigger_tamper_is_detected_by_fact_digest(self):
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(root)
            try:
                qa = WikidictNamespaceQA(corpus)
                receipt = qa.run_legacy(imported["import_run_id"])
                connection = corpus.connect()
                try:
                    trigger_sql = connection.execute(
                        """
                        SELECT sql FROM sqlite_master
                        WHERE type='trigger'
                          AND name='wikidict_anomaly_facts_no_update'
                        """
                    ).fetchone()[0]
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(
                        "DROP TRIGGER wikidict_anomaly_facts_no_update"
                    )
                    connection.execute(
                        """
                        UPDATE wikidict_anomaly_facts
                        SET occurrence_count=occurrence_count+1
                        WHERE qa_run_id=?
                        """,
                        (receipt["qa_run_id"],),
                    )
                    connection.execute(trigger_sql)
                    connection.commit()
                finally:
                    connection.close()
                audit = qa.integrity_audit(receipt["qa_run_id"])
                self.assertFalse(audit["ok"])
                self.assertTrue(
                    any(
                        error.endswith(":qa_anomaly_fact_identity_mismatch")
                        for error in audit["errors"]
                    ),
                    audit,
                )
                corpus_audit = corpus.integrity_audit()
                self.assertFalse(corpus_audit["ok"])
                self.assertTrue(
                    any(
                        error.startswith("wikidict_qa:")
                        and error.endswith(":qa_anomaly_fact_identity_mismatch")
                        for error in corpus_audit["errors"]
                    ),
                    corpus_audit,
                )
            finally:
                corpus.close()
                manager.close()

    def test_qa_transaction_authorizer_denies_same_count_and_qa_updates(self):
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(root)
            denied = {}

            def probe(stage, connection):
                statements = {}
                if stage == "authorizer_installed":
                    statements = {
                        "title_aliases_update": (
                            "UPDATE title_aliases SET alias_text=alias_text"
                        ),
                        "rejects_update": "UPDATE rejects SET reason_code=reason_code",
                        "coverage_pairs_update": (
                            "UPDATE coverage_pairs SET row_count=row_count"
                        ),
                        "projection_metadata_update": (
                            "UPDATE projection_metadata SET row_count=row_count"
                        ),
                        "non_qa_insert": (
                            "INSERT INTO title_aliases("
                            "alias_id,title_id,language,alias_kind,alias_text,"
                            "alias_nfc,search_text) VALUES "
                            "('fixture:forbidden','fixture:missing','en','nfc',"
                            "'x','x','x')"
                        ),
                    }
                elif stage == "facts_published":
                    statements = {
                        "qa_fact_update": (
                            "UPDATE wikidict_anomaly_facts "
                            "SET occurrence_count=occurrence_count"
                        ),
                        "qa_run_replace": (
                            "INSERT OR REPLACE INTO wikidict_qa_runs "
                            "SELECT * FROM wikidict_qa_runs LIMIT 1"
                        ),
                        "qa_fact_replace": (
                            "INSERT OR REPLACE INTO wikidict_anomaly_facts "
                            "SELECT * FROM wikidict_anomaly_facts LIMIT 1"
                        ),
                    }
                for name, statement in statements.items():
                    try:
                        connection.execute(statement)
                    except sqlite3.DatabaseError as exc:
                        denied[name] = str(exc)
                    else:
                        self.fail("authorizer allowed mutation probe: " + name)

            try:
                qa = WikidictNamespaceQA(corpus, _test_fault_hook=probe)
                receipt = qa.run_legacy(imported["import_run_id"])
                self.assertEqual(
                    set(denied),
                    {
                        "title_aliases_update",
                        "rejects_update",
                        "coverage_pairs_update",
                        "projection_metadata_update",
                        "non_qa_insert",
                        "qa_fact_update",
                        "qa_run_replace",
                        "qa_fact_replace",
                    },
                )
                self.assertTrue(
                    all(
                        "not authorized" in denied[name]
                        for name in (
                            "title_aliases_update",
                            "rejects_update",
                            "coverage_pairs_update",
                            "projection_metadata_update",
                            "non_qa_insert",
                            "qa_fact_update",
                        )
                    ),
                    denied,
                )
                self.assertIn("replace conflict", denied["qa_run_replace"])
                self.assertIn("replace conflict", denied["qa_fact_replace"])
                self.assertEqual(
                    set(receipt["output_deltas"]), set(_PROTECTED_MAIN_TABLES)
                )
                self.assertTrue(qa.integrity_audit()["ok"])
            finally:
                corpus.close()
                manager.close()

    def test_full_rederivation_detects_coordinated_fact_and_receipt_tamper(self):
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(root)
            try:
                qa = WikidictNamespaceQA(corpus)
                receipt = qa.run_legacy(imported["import_run_id"])
                qa_run_id = receipt["qa_run_id"]
                connection = corpus.connect()
                try:
                    trigger_sql = {
                        name: connection.execute(
                            "SELECT sql FROM sqlite_master "
                            "WHERE type='trigger' AND name=?",
                            (name,),
                        ).fetchone()[0]
                        for name in (
                            "wikidict_anomaly_facts_no_delete",
                            "wikidict_qa_runs_no_update",
                        )
                    }
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(
                        "DROP TRIGGER wikidict_anomaly_facts_no_delete"
                    )
                    connection.execute("DROP TRIGGER wikidict_qa_runs_no_update")
                    connection.execute(
                        "DELETE FROM wikidict_anomaly_facts WHERE qa_run_id=?",
                        (qa_run_id,),
                    )
                    qa_row = connection.execute(
                        "SELECT * FROM wikidict_qa_runs WHERE qa_run_id=?",
                        (qa_run_id,),
                    ).fetchone()
                    authority = qa._authority(
                        connection, str(qa_row["import_run_id"])
                    )
                    altered_counts = qa._stored_counts(qa_row)
                    altered_counts.update(
                        {
                            "anomaly_fact_count": 0,
                            "anomaly_rows": 0,
                            "anomaly_occurrences": 0,
                            "quarantined_rows": altered_counts["quarantined_rows"]
                            - 1,
                        }
                    )
                    escaped = qa_run_id.replace("'", "''")
                    scoped_tables = tuple(
                        (
                            table,
                            "(SELECT %s FROM %s WHERE qa_run_id='%s')"
                            % (",".join(columns), table, escaped),
                            columns,
                        )
                        for table, columns in _FACT_TABLES
                    )
                    altered_facts_sha256 = _facts_digest(
                        connection, scoped_tables
                    )
                    altered_receipt = qa._build_receipt(
                        authority,
                        qa_run_id,
                        altered_counts,
                        altered_facts_sha256,
                    )
                    altered_json = canonical_json(altered_receipt)
                    connection.execute(
                        """
                        UPDATE wikidict_qa_runs
                        SET anomaly_fact_count=0,anomaly_rows=0,
                            anomaly_occurrences=0,quarantined_rows=?,
                            facts_sha256=?,receipt_json=?,receipt_sha256=?
                        WHERE qa_run_id=?
                        """,
                        (
                            altered_counts["quarantined_rows"],
                            altered_facts_sha256,
                            altered_json,
                            sha(altered_json.encode("utf-8")),
                            qa_run_id,
                        ),
                    )
                    connection.execute(
                        trigger_sql["wikidict_anomaly_facts_no_delete"]
                    )
                    connection.execute(trigger_sql["wikidict_qa_runs_no_update"])
                    connection.commit()
                finally:
                    connection.close()

                fast = qa.receipt_audit(qa_run_id)
                self.assertTrue(fast["ok"], fast)
                full = qa.integrity_audit(qa_run_id)
                self.assertFalse(full["ok"], full)
                self.assertTrue(
                    any(
                        error.endswith(":qa_expected_count_mismatch")
                        for error in full["errors"]
                    ),
                    full,
                )
                corpus_audit = corpus.integrity_audit()
                self.assertFalse(corpus_audit["ok"], corpus_audit)
                self.assertTrue(
                    any(
                        error.startswith("wikidict_qa:")
                        and error.endswith(":qa_expected_count_mismatch")
                        for error in corpus_audit["errors"]
                    ),
                    corpus_audit,
                )
            finally:
                corpus.close()
                manager.close()

    def test_malformed_namespace_fact_reports_unhealthy_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(root)
            try:
                qa = WikidictNamespaceQA(corpus)
                receipt = qa.run_legacy(imported["import_run_id"])
                connection = corpus.connect()
                try:
                    trigger_sql = connection.execute(
                        """
                        SELECT sql FROM sqlite_master
                        WHERE type='trigger'
                          AND name='wikidict_namespace_quarantines_no_update'
                        """
                    ).fetchone()[0]
                    no_colon_row = connection.execute(
                        """
                        SELECT source_row.source_row_id
                        FROM file_imports AS file_import
                        JOIN source_rows AS source_row
                          ON source_row.file_import_id=file_import.file_import_id
                        WHERE file_import.import_run_id=?
                          AND instr(source_row.source_text_utf8,X'3A')=0
                          AND NOT EXISTS (
                              SELECT 1
                              FROM wikidict_namespace_quarantines AS fact
                              WHERE fact.qa_run_id=?
                                AND fact.source_row_id=source_row.source_row_id
                                AND fact.field_role='source'
                          )
                        ORDER BY source_row.file_import_id,source_row.line_number
                        LIMIT 1
                        """,
                        (imported["import_run_id"], receipt["qa_run_id"]),
                    ).fetchone()[0]
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(
                        "DROP TRIGGER wikidict_namespace_quarantines_no_update"
                    )
                    connection.execute(
                        """
                        UPDATE wikidict_namespace_quarantines
                        SET source_row_id=?
                        WHERE qa_run_id=? AND field_role='source'
                          AND fact_ordinal=(
                              SELECT MIN(fact_ordinal)
                              FROM wikidict_namespace_quarantines
                              WHERE qa_run_id=? AND field_role='source'
                          )
                        """,
                        (
                            no_colon_row,
                            receipt["qa_run_id"],
                            receipt["qa_run_id"],
                        ),
                    )
                    connection.execute(trigger_sql)
                    connection.commit()
                finally:
                    connection.close()

                for audit in (
                    qa.receipt_audit(receipt["qa_run_id"]),
                    qa.integrity_audit(receipt["qa_run_id"]),
                ):
                    self.assertFalse(audit["ok"], audit)
                    self.assertTrue(
                        any(
                            error.endswith(
                                ":qa_namespace_fact_identity_mismatch"
                            )
                            for error in audit["errors"]
                        ),
                        audit,
                    )
                corpus_audit = corpus.integrity_audit()
                self.assertFalse(corpus_audit["ok"], corpus_audit)
                self.assertTrue(
                    any(
                        error.startswith("wikidict_qa:")
                        and error.endswith(
                            ":qa_namespace_fact_identity_mismatch"
                        )
                        for error in corpus_audit["errors"]
                    ),
                    corpus_audit,
                )
            finally:
                corpus.close()
                manager.close()

    def test_stale_only_receipt_does_not_satisfy_current_qa_requirement(self):
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(root)
            try:
                connection = corpus.connect()
                try:
                    authority = connection.execute(
                        "SELECT * FROM import_authorities WHERE import_run_id=?",
                        (imported["import_run_id"],),
                    ).fetchone()
                    stale = {
                        "qa_run_id": "fixture:stale-qa",
                        "import_run_id": imported["import_run_id"],
                        "dataset_id": authority["dataset_id"],
                        "source_import_digest": authority["import_digest"],
                        "source_parser_version": authority["parser_version"],
                        "policy_version": "hapa.language.wikidict-namespace-qa.v0",
                        "prefix_registry_sha256": "0" * 64,
                        "physical_rows": 11,
                        "classified_namespace_zero_rows": 0,
                        "namespace_quarantined_rows": 0,
                        "known_non_main_namespace_rows": 0,
                        "unknown_colon_prefix_rows": 0,
                        "unknown_namespace_rows": 11,
                        "quarantined_rows": 0,
                        "namespace_fact_count": 0,
                        "anomaly_fact_count": 0,
                        "anomaly_rows": 0,
                        "anomaly_occurrences": 0,
                        "reciprocal_disagreement_count": 0,
                        "reciprocal_member_rows": 0,
                        "discovery_eligible_rows": 0,
                        "gap_job_eligible_rows": 0,
                        "card_job_eligible_rows": 0,
                        "facts_sha256": "e" * 64,
                        "receipt_sha256": "f" * 64,
                        "receipt_json": "{}",
                        "status": "verified_with_quarantine",
                    }
                    columns = tuple(stale)
                    connection.execute(
                        "INSERT INTO wikidict_qa_runs(%s) VALUES (%s)"
                        % (
                            ",".join(columns),
                            ",".join("?" for _ in columns),
                        ),
                        tuple(stale[column] for column in columns),
                    )
                    connection.commit()
                finally:
                    connection.close()
                qa = WikidictNamespaceQA(corpus)
                stale_only = qa.integrity_audit()
                self.assertFalse(stale_only["ok"], stale_only)
                self.assertEqual(stale_only["counts"]["missing_current_qa"], 1)
                self.assertEqual(stale_only["counts"]["stale_qa_receipts"], 1)
                current = qa.run_legacy(imported["import_run_id"])
                complete = qa.integrity_audit(current["qa_run_id"])
                self.assertTrue(complete["ok"], complete)
                self.assertEqual(complete["counts"]["stale_qa_receipts"], 1)
                requested_stale = qa.receipt_audit(stale["qa_run_id"])
                self.assertFalse(requested_stale["ok"], requested_stale)
                self.assertTrue(
                    any(
                        error.endswith(":qa_requested_receipt_is_stale")
                        for error in requested_stale["errors"]
                    ),
                    requested_stale,
                )
            finally:
                corpus.close()
                manager.close()

    def test_100k_source_order_probe_uses_bounded_apis_and_partial_candidates(self):
        forward_rows = [b"water\tacqua\n"]
        forward_rows.extend(
            ("term%06d\tvoce%06d\n" % (index, index)).encode("ascii")
            for index in range(99_999)
        )
        forward = b"".join(forward_rows)
        with tempfile.TemporaryDirectory() as root:
            _state, manager, corpus, imported = self.import_fixture(
                root,
                forward=forward,
                reverse=b"acqua\taqua\n",
                wordlist=b"parola\n",
            )
            try:
                qa = WikidictNamespaceQA(corpus)
                started = time.monotonic()
                receipt = qa.run_legacy(imported["import_run_id"])
                qa_seconds = time.monotonic() - started
                self.assertEqual(receipt["counts"]["physical_rows"], 100_002)
                self.assertEqual(
                    receipt["counts"]["reciprocal_disagreement_count"], 1
                )
                self.assertLess(qa_seconds, 60.0)

                plan = qa.query_plan_audit()
                self.assertTrue(plan["ok"], plan)
                self.assertIn(
                    "source_rows_namespace_candidate_idx",
                    plan["plans"]["stage_namespace"]["expected_indexes"],
                )
                self.assertIn(
                    "source_rows_anomaly_candidate_idx",
                    plan["plans"]["stage_anomaly"]["expected_indexes"],
                )
                query_started = time.monotonic()
                self.assertEqual(
                    len(qa.query_legacy_gate(receipt["qa_run_id"], limit=25)), 25
                )
                self.assertEqual(
                    len(
                        qa.query_unknown_namespace(
                            receipt["qa_run_id"], limit=25
                        )
                    ),
                    25,
                )
                self.assertLess(time.monotonic() - query_started, 5.0)
                audit_started = time.monotonic()
                full = qa.integrity_audit(receipt["qa_run_id"])
                self.assertTrue(full["ok"], full)
                self.assertLess(time.monotonic() - audit_started, 60.0)
            finally:
                corpus.close()
                manager.close()

    def test_populated_v2_migrates_to_current_and_composite_foreign_keys_insert(self):
        with tempfile.TemporaryDirectory() as root:
            path = create_v2_database(root)
            store = CorpusStore(root)
            try:
                connection = store.connect()
                try:
                    self.assertEqual(
                        connection.execute("PRAGMA user_version").fetchone()[0],
                        CORPUS_SCHEMA_VERSION,
                    )
                    self.assertEqual(
                        connection.execute(
                            "SELECT display_text FROM titles"
                        ).fetchone()[0],
                        "populated v2 sentinel",
                    )
                    self.assertEqual(
                        [
                            tuple(row[:2])
                            for row in connection.execute(
                                """
                                SELECT version,migration_sha256
                                FROM schema_migrations ORDER BY version
                                """
                            )
                        ],
                        [
                            (1, MIGRATION_DIGESTS[1]),
                            (2, MIGRATION_DIGESTS[2]),
                            (3, MIGRATION_DIGESTS[3]),
                            (4, MIGRATION_DIGESTS[4]),
                        ],
                    )
                    self.assertEqual(
                        connection.execute("PRAGMA foreign_key_check").fetchall(), []
                    )
                finally:
                    connection.close()

                dataset = store.register_dataset(
                    {
                        "snapshot_id": "fixture:v2-to-v3:snapshot",
                        "catalog_id": "fixture:v2-to-v3:catalog",
                        "source_kind": "wikidict_fixture",
                        "source_revision": "1" * 40,
                        "artifact_manifest_sha256": "a" * 64,
                        "license_identifier": "CC0-1.0",
                    }
                )
                imported = store.record_import_run(
                    {
                        "dataset_id": dataset["dataset_id"],
                        "status": "verified",
                        "imported_rows": 0,
                        "rejected_rows": 0,
                        "receipt": {"fixture": "v2-to-v3"},
                    }
                )
                connection = store.connect()
                try:
                    connection.execute("BEGIN IMMEDIATE")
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
                            imported["import_run_id"],
                            dataset["dataset_id"],
                            "fixture:v2-to-v3:job",
                            "b" * 64,
                            dataset["snapshot_id"],
                            dataset["artifact_manifest_sha256"],
                            "c" * 64,
                            PARSER_VERSION,
                            "interwiki_title_alignment_not_lexical_equivalence",
                            "d" * 64,
                        ),
                    )
                    qa_record = {
                        "qa_run_id": "fixture:v2-to-v3:qa",
                        "import_run_id": imported["import_run_id"],
                        "dataset_id": dataset["dataset_id"],
                        "source_import_digest": "d" * 64,
                        "source_parser_version": PARSER_VERSION,
                        "policy_version": QA_POLICY_VERSION,
                        "prefix_registry_sha256": PREFIX_REGISTRY_SHA256,
                        "physical_rows": 0,
                        "classified_namespace_zero_rows": 0,
                        "namespace_quarantined_rows": 0,
                        "known_non_main_namespace_rows": 0,
                        "unknown_colon_prefix_rows": 0,
                        "unknown_namespace_rows": 0,
                        "quarantined_rows": 0,
                        "namespace_fact_count": 0,
                        "anomaly_fact_count": 0,
                        "anomaly_rows": 0,
                        "anomaly_occurrences": 0,
                        "reciprocal_disagreement_count": 0,
                        "reciprocal_member_rows": 0,
                        "discovery_eligible_rows": 0,
                        "gap_job_eligible_rows": 0,
                        "card_job_eligible_rows": 0,
                        "facts_sha256": "e" * 64,
                        "receipt_sha256": "f" * 64,
                        "receipt_json": "{}",
                        "status": "verified_with_quarantine",
                    }
                    columns = tuple(qa_record)
                    connection.execute(
                        "INSERT INTO wikidict_qa_runs(%s) VALUES (%s)"
                        % (
                            ",".join(columns),
                            ",".join("?" for _ in columns),
                        ),
                        tuple(qa_record[column] for column in columns),
                    )
                    connection.commit()
                    self.assertEqual(
                        connection.execute(
                            "SELECT COUNT(*) FROM wikidict_qa_runs"
                        ).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        connection.execute("PRAGMA foreign_key_check").fetchall(), []
                    )
                finally:
                    connection.close()
                self.assertTrue(path.exists())
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
