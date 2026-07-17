import copy
import hashlib
import inspect
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hapa_language.corpus_query as corpus_query_module
from hapa_language.corpus_query import (
    CorpusQueryCore,
    CorpusQueryError,
    LegacyQueryIndexBuilder,
    LegacySnapshotIndex,
    QUERY_INDEX_SCHEMA,
    QUERY_INDEX_SCHEMA_V1,
    QUERY_RECEIPT_SCHEMA,
    QUERY_RECEIPT_SCHEMA_V1,
    QUERY_SCHEMA_FINGERPRINT_V2,
    QUERY_STORAGE_PROFILE_V1,
    QUERY_STORAGE_PROFILE_V2,
    QUERY_USER_VERSION,
    QUERY_USER_VERSION_V1,
    legacy_query_index_directory,
    legacy_query_receipt_path,
    persist_current_snapshot_debt,
)
from hapa_language.events import canonical_json
from hapa_language.wikidict_current_refresh import (
    CAPACITY_SCHEMA,
    _capacity_receipt_digest,
)
from hapa_language.wikidict_slices import (
    COVERAGE_TRUTH,
    TRUTH_BOUNDARY,
    WikidictSliceProjector,
)
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


_PRE_V2_SCHEMA_SQL = """
PRAGMA application_id=1212961097;
PRAGMA user_version=1;
PRAGMA journal_mode=DELETE;
PRAGMA synchronous=FULL;
PRAGMA foreign_keys=ON;
CREATE TABLE entries(
  snapshot_id TEXT NOT NULL,
  row_id TEXT PRIMARY KEY,
  file_import_id TEXT NOT NULL,
  file_id TEXT NOT NULL,
  source_path TEXT NOT NULL,
  source_revision TEXT NOT NULL,
  line_number INTEGER NOT NULL,
  row_kind TEXT NOT NULL CHECK(row_kind IN ('pair','wordlist')),
  source_language TEXT NOT NULL,
  target_language TEXT,
  source_bytes BLOB NOT NULL,
  target_bytes BLOB,
  source_sha256 TEXT NOT NULL,
  target_sha256 TEXT,
  classification TEXT NOT NULL,
  semantic_eligibility TEXT NOT NULL,
  namespace_status TEXT NOT NULL,
  semantic_status TEXT NOT NULL,
  evidence_source TEXT NOT NULL,
  discovery_eligible INTEGER NOT NULL CHECK(discovery_eligible=0),
  uncertainty TEXT NOT NULL
);
CREATE INDEX entries_exact_idx ON entries(
  snapshot_id,source_language,target_language,source_sha256,source_bytes,row_id
);
CREATE INDEX entries_exact_all_idx ON entries(
  snapshot_id,source_language,source_sha256,source_bytes,row_id
);
CREATE INDEX entries_prefix_idx ON entries(
  snapshot_id,source_language,target_language,source_bytes,row_id
);
CREATE INDEX entries_prefix_all_idx ON entries(
  snapshot_id,source_language,source_bytes,row_id
);
CREATE INDEX entries_target_idx ON entries(
  snapshot_id,source_language,target_language,target_bytes,source_bytes,row_id
) WHERE row_kind='pair';
CREATE INDEX entries_direction_idx ON entries(
  snapshot_id,source_language,target_language,row_id
);
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
"""


class CorpusQueryCoreTests(unittest.TestCase):
    @staticmethod
    def _live_capacity_block() -> dict:
        measured = datetime.now(timezone.utc)
        expires = measured + timedelta(minutes=5)
        receipt = {
            "schema": CAPACITY_SCHEMA,
            "append_only_observation": True,
            "measured_at": measured.isoformat(timespec="milliseconds").replace(
                "+00:00", "Z"
            ),
            "expires_at": expires.isoformat(timespec="milliseconds").replace(
                "+00:00", "Z"
            ),
            "ok": False,
            "result": "capacity_blocked",
        }
        receipt["receipt_digest"] = _capacity_receipt_digest(receipt)
        return receipt

    def _sealed_corpus(self, root):
        root.mkdir(parents=True, exist_ok=True)
        fixture = root / "fixture"
        fixture.mkdir()
        registry, contract = make_slice_fixture(fixture)
        state = root / "state"
        corpus, imported, qa, acquisition = import_and_qa(
            fixture,
            state,
            registry,
            contract,
            "2026-07-16T01:00:00.000Z",
        )
        seal = WikidictSliceProjector(corpus, registry).seal(
            imported["import_run_id"], qa["qa_run_id"], acquisition
        )
        return state, corpus, seal

    def _build(self, root, storage_profile=None):
        state, corpus, seal = self._sealed_corpus(root)
        builder = (
            LegacyQueryIndexBuilder(state, corpus, seal)
            if storage_profile is None
            else LegacyQueryIndexBuilder(
                state, corpus, seal, storage_profile=storage_profile
            )
        )
        receipt = builder.build()
        directory = legacy_query_index_directory(state, receipt)
        return state, corpus, seal, receipt, directory

    def _build_profile_pair(self, root):
        state, corpus, seal = self._sealed_corpus(root)
        v1 = LegacyQueryIndexBuilder(
            state, corpus, seal, storage_profile=QUERY_STORAGE_PROFILE_V1
        ).build()
        v2 = LegacyQueryIndexBuilder(
            state, corpus, seal, storage_profile=QUERY_STORAGE_PROFILE_V2
        ).build()
        return (
            state,
            corpus,
            seal,
            v1,
            legacy_query_index_directory(state, v1),
            v2,
            legacy_query_index_directory(state, v2),
        )

    @staticmethod
    def _schema_fingerprint(connection):
        rows = [
            list(row)
            for row in connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name,tbl_name,sql"
            )
        ]
        return hashlib.sha256(canonical_json(rows).encode("utf-8")).hexdigest()

    @staticmethod
    def _write_receipt(directory, value):
        basis = {key: item for key, item in value.items() if key != "receipt_sha256"}
        value["receipt_sha256"] = hashlib.sha256(
            canonical_json(basis).encode("utf-8")
        ).hexdigest()
        (directory / "receipt.json").write_text(
            canonical_json(value) + "\n", encoding="utf-8"
        )

    @classmethod
    def _bind_receipt_to_database(cls, directory, value, *, bind_schema=False):
        database = directory / "index.sqlite3"
        raw = database.read_bytes()
        value["database_bytes"] = len(raw)
        value["database_sha256"] = hashlib.sha256(raw).hexdigest()
        if bind_schema:
            connection = sqlite3.connect(str(database))
            try:
                value["schema_fingerprint"] = cls._schema_fingerprint(connection)
            finally:
                connection.close()
        cls._write_receipt(directory, value)

    @classmethod
    def _write_independent_pre_v2_fixture(cls, directory):
        """Write a frozen v1 artifact without invoking the production builder."""

        directory.mkdir(parents=True)
        database = directory / "index.sqlite3"
        stable_digest = hashlib.sha256(b"independent-pre-v2-fixture").hexdigest()
        snapshot_id = (
            "urn:hapa:language:wikidict-snapshot:legacy:sha256:" + stable_digest
        )
        source_bytes = b"water"
        source_sha256 = hashlib.sha256(source_bytes).hexdigest()
        row_id = hashlib.sha256(b"independent-pre-v2-row").hexdigest()
        basis = [
            row_id,
            "fixture-import",
            "fixture-file",
            "wikidict-en/en.txt",
            "fixture-revision",
            1,
            "wordlist",
            "en",
            None,
            source_bytes.hex(),
            None,
            source_sha256,
            None,
            "wikidict_wordlist_title",
            "evidence_only",
            "unknown_namespace",
            "monolingual_title_membership_only",
        ]
        index_content_sha256 = hashlib.sha256(
            (canonical_json(basis) + "\n").encode("utf-8")
        ).hexdigest()
        connection = sqlite3.connect(str(database), isolation_level=None)
        try:
            connection.executescript(
                "\n".join(
                    "        " + line if line else line
                    for line in _PRE_V2_SCHEMA_SQL.splitlines()
                )
            )
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    snapshot_id,
                    row_id,
                    "fixture-import",
                    "fixture-file",
                    "wikidict-en/en.txt",
                    "fixture-revision",
                    1,
                    "wordlist",
                    "en",
                    None,
                    source_bytes,
                    None,
                    source_sha256,
                    None,
                    "wikidict_wordlist_title",
                    "evidence_only",
                    "unknown_namespace",
                    "monolingual_title_membership_only",
                    "wikidict_legacy_exact_source_row",
                    0,
                    "numeric_namespace_unknown_and_title_alignment_not_lexical_equivalence",
                ),
            )
            connection.executemany(
                "INSERT INTO metadata(key,value) VALUES (?,?)",
                (
                    ("index_content_sha256", index_content_sha256),
                    ("schema", QUERY_INDEX_SCHEMA_V1),
                    ("snapshot_id", snapshot_id),
                    ("stable_content_sha256", stable_digest),
                ),
            )
            connection.commit()
            connection.execute("VACUUM")
            schema_fingerprint = cls._schema_fingerprint(connection)
        finally:
            connection.close()
        raw = database.read_bytes()
        receipt_basis = {
            "schema": QUERY_RECEIPT_SCHEMA_V1,
            "snapshot_id": snapshot_id,
            "snapshot_kind": "legacy_slice",
            "stable_content_sha256": stable_digest,
            "custody_receipt_sha256": hashlib.sha256(b"custody").hexdigest(),
            "slice_receipt_sha256": hashlib.sha256(b"slice").hexdigest(),
            "corpus_digest": hashlib.sha256(b"corpus").hexdigest(),
            "index_content_sha256": index_content_sha256,
            "row_count": 1,
            "database_bytes": len(raw),
            "database_sha256": hashlib.sha256(raw).hexdigest(),
            "sqlite_application_id": 1212961097,
            "sqlite_user_version": 1,
            "schema_fingerprint": schema_fingerprint,
            "languages": ["en"],
            "coverage_sha256": hashlib.sha256(b"coverage").hexdigest(),
            "fixtures_sha256": hashlib.sha256(b"fixtures").hexdigest(),
            "topology_summary": {
                "ordered_direction_count": 0,
                "available_direction_count": 0,
                "resource_debt_direction_count": 0,
                "unordered_pair_count": 0,
                "reciprocal_unordered_pair_count": 0,
                "one_way_unordered_pair_count": 0,
                "absent_unordered_pair_count": 0,
            },
            "truth_boundary": TRUTH_BOUNDARY,
            "coverage_truth": COVERAGE_TRUTH,
            "accepted_for_teaching": False,
            "discovery_eligible_rows": 0,
            "built_at": "2026-07-15T00:00:00.000Z",
        }
        receipt = {
            **receipt_basis,
            "receipt_sha256": hashlib.sha256(
                canonical_json(receipt_basis).encode("utf-8")
            ).hexdigest(),
        }
        (directory / "receipt.json").write_text(
            canonical_json(receipt) + "\n", encoding="utf-8"
        )
        return receipt

    def test_public_v1_defaults_and_independent_pre_v2_fixture_remain_readable(self):
        self.assertEqual(QUERY_INDEX_SCHEMA, QUERY_INDEX_SCHEMA_V1)
        self.assertEqual(QUERY_RECEIPT_SCHEMA, QUERY_RECEIPT_SCHEMA_V1)
        self.assertEqual(QUERY_USER_VERSION, QUERY_USER_VERSION_V1)
        self.assertEqual(
            QUERY_SCHEMA_FINGERPRINT_V2,
            corpus_query_module._expected_schema_fingerprint(
                QUERY_STORAGE_PROFILE_V2
            ),
        )
        self.assertEqual(
            inspect.signature(LegacyQueryIndexBuilder.__init__)
            .parameters["storage_profile"]
            .default,
            QUERY_STORAGE_PROFILE_V1,
        )
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "pre-v2-index"
            receipt = self._write_independent_pre_v2_fixture(directory)
            with mock.patch.object(
                LegacyQueryIndexBuilder,
                "build",
                side_effect=AssertionError("independent fixture must not use builder"),
            ):
                core = CorpusQueryCore(directory)
                try:
                    result = core.exact_title(
                        receipt["snapshot_id"], "en", "water", limit=5
                    )
                    self.assertEqual(result["count"], 1)
                    self.assertEqual(
                        result["items"][0]["original_string"], "water"
                    )
                    self.assertEqual(core.health(receipt["snapshot_id"])["row_count"], 1)
                finally:
                    core.close()

    def test_bounded_queries_have_deterministic_truthful_envelopes(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, corpus, seal, receipt, directory = self._build(Path(temporary))
            core = CorpusQueryCore(directory)
            try:
                snapshot = receipt["snapshot_id"]
                exact = core.exact_title(snapshot, "en", "water", limit=20)
                self.assertGreaterEqual(exact["count"], 4)
                self.assertTrue(all(item["script"] == "not_inferred" for item in exact["items"]))
                self.assertTrue(all(item["eligibility"]["discovery_eligible"] is False for item in exact["items"]))
                self.assertFalse(exact["lexical_equivalence_claimed"])
                self.assertEqual(exact, core.exact_title(snapshot, "en", b"water", limit=20))

                prefix = core.prefix_title(snapshot, "en", "wat", target_language="ja")
                self.assertEqual(prefix["count"], 1)
                self.assertEqual(prefix["items"][0]["target_original_string"], "水")

                first = core.pair(snapshot, "en", "it", limit=2)
                self.assertEqual(first["count"], 2)
                self.assertIsNotNone(first["next_cursor"])
                second = core.pair(
                    snapshot, "en", "it", limit=2, cursor=first["next_cursor"]
                )
                self.assertNotEqual(
                    [item["identity"] for item in first["items"]],
                    [item["identity"] for item in second["items"]],
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    core.pair(snapshot, "en", "ja", limit=2, cursor=first["next_cursor"])
                self.assertEqual(rejected.exception.code, "cursor_invalid")

                scan_first = core.scan(snapshot, limit=2)
                self.assertEqual(scan_first["count"], 2)
                self.assertIsNotNone(scan_first["next_cursor"])
                scan_second = core.scan(
                    snapshot, limit=2, cursor=scan_first["next_cursor"]
                )
                self.assertTrue(
                    set(item["identity"] for item in scan_first["items"]).isdisjoint(
                        item["identity"] for item in scan_second["items"]
                    )
                )
                with self.assertRaises(CorpusQueryError) as scan_reuse:
                    core.neighborhood(
                        snapshot,
                        "en",
                        "water",
                        limit=2,
                        cursor=scan_first["next_cursor"],
                    )
                self.assertEqual(scan_reuse.exception.code, "cursor_invalid")

                neighborhood = core.neighborhood(
                    snapshot, "en", "water", limit=2
                )
                self.assertEqual(neighborhood["count"], 2)
                self.assertIsNotNone(neighborhood["next_cursor"])
                neighborhood_second = core.neighborhood(
                    snapshot,
                    "en",
                    "water",
                    limit=2,
                    cursor=neighborhood["next_cursor"],
                )
                self.assertGreaterEqual(neighborhood_second["count"], 1)
                reciprocal = core.reciprocal(snapshot, "en", "ja", "water")
                self.assertEqual(reciprocal["count"], 1)
                cycle = core.cycle(snapshot, ["en", "ja", "zh"], "water")
                self.assertEqual(cycle["count"], 1)
                self.assertTrue(cycle["items"][0]["cycle_evidence_only"])

                coverage = core.coverage(snapshot)
                health = core.health(snapshot)
                self.assertEqual(coverage, core.coverage(snapshot))
                self.assertTrue(health["ok"])
                self.assertEqual(health["row_count"], receipt["row_count"])
                self.assertTrue(core.query_plan_audit()["ok"])
                status = core.status()
                self.assertEqual(status["current"]["status"], "missing_current_snapshot")
                legacy = persist_current_snapshot_debt(
                    state, {"ok": False, "result": "insufficient_capacity"}
                )
                self.assertEqual(legacy["status"], "missing_current_snapshot")
                self.assertTrue(legacy["capacity_observation_expired"])
                capacity_block = self._live_capacity_block()
                persisted = persist_current_snapshot_debt(state, capacity_block)
                self.assertEqual(persisted["status"], "capacity_blocked")
                self.assertTrue(persisted["capacity_receipt_live"])
                self.assertTrue(Path(persisted["receipt_path"]).is_file())
                blocked = CorpusQueryCore(
                    directory,
                    current_capacity_receipt=capacity_block,
                )
                try:
                    self.assertEqual(blocked.status()["current"]["status"], "capacity_blocked")
                finally:
                    blocked.close()
            finally:
                core.close()
                corpus.close()

    def test_current_scan_cursor_uses_the_exact_sqlite_tuple_order(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute(
            "CREATE TABLE topic_edges("
            "qid TEXT NOT NULL,source_language TEXT NOT NULL,"
            "target_language TEXT NOT NULL,source_title BLOB NOT NULL,"
            "target_title BLOB NOT NULL,relation TEXT NOT NULL)"
        )
        for qid in ("Q2", "Q10", "Q1"):
            connection.execute(
                "INSERT INTO topic_edges VALUES (?,?,?,?,?,?)",
                (qid, "en", "it", qid.encode("ascii"), b"target", "topic_alignment"),
            )
        snapshot_id = "urn:hapa:language:test-current-scan"
        provider = SimpleNamespace(
            connection=connection,
            kind="current_staged",
            snapshot_id=snapshot_id,
        )
        core = CorpusQueryCore.__new__(CorpusQueryCore)
        core.providers = {snapshot_id: provider}
        try:
            identities = []
            cursor = None
            while True:
                page = core.scan(snapshot_id, limit=1, cursor=cursor)
                identities.extend(item["identity"] for item in page["items"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            self.assertEqual(
                identities,
                ["Q1|en|it", "Q10|en|it", "Q2|en|it"],
            )
        finally:
            connection.close()

    def test_compact_v2_coexists_with_v1_and_preserves_all_query_semantics(self):
        with tempfile.TemporaryDirectory() as temporary:
            (
                state,
                corpus,
                seal,
                v1_receipt,
                v1_directory,
                v2_receipt,
                v2_directory,
            ) = self._build_profile_pair(Path(temporary))
            self.assertNotEqual(v1_directory, v2_directory)
            self.assertTrue(v1_directory.is_dir())
            self.assertTrue(v2_directory.is_dir())
            self.assertEqual(v1_receipt["sqlite_user_version"], 1)
            self.assertEqual(v2_receipt["sqlite_user_version"], 2)
            self.assertEqual(v2_receipt["storage_profile"], QUERY_STORAGE_PROFILE_V2)
            for field in ("stable_content_sha256", "index_content_sha256", "row_count"):
                self.assertEqual(v1_receipt[field], v2_receipt[field])

            v1 = CorpusQueryCore(v1_directory)
            v2 = CorpusQueryCore(v2_directory)
            snapshot = v1_receipt["snapshot_id"]
            try:
                calls = (
                    lambda core: core.exact_title(snapshot, "en", "water", limit=20),
                    lambda core: core.prefix_title(
                        snapshot, "en", "wat", target_language="ja"
                    ),
                    lambda core: core.pair(snapshot, "en", "it", limit=2),
                    lambda core: core.neighborhood(snapshot, "en", "water"),
                    lambda core: core.reciprocal(snapshot, "en", "ja", "water"),
                    lambda core: core.cycle(snapshot, ["en", "ja", "zh"], "water"),
                    lambda core: core.coverage(snapshot),
                    lambda core: core.health(snapshot),
                )
                for call in calls:
                    self.assertEqual(call(v1), call(v2))
                first_v1 = v1.pair(snapshot, "en", "it", limit=2)
                first_v2 = v2.pair(snapshot, "en", "it", limit=2)
                self.assertEqual(first_v1, first_v2)
                self.assertIsNotNone(first_v1["next_cursor"])
                second_v1 = v1.pair(
                    snapshot,
                    "en",
                    "it",
                    limit=2,
                    cursor=first_v1["next_cursor"],
                )
                second_v2 = v2.pair(
                    snapshot,
                    "en",
                    "it",
                    limit=2,
                    cursor=first_v2["next_cursor"],
                )
                cross_replay = v2.pair(
                    snapshot,
                    "en",
                    "it",
                    limit=2,
                    cursor=first_v1["next_cursor"],
                )
                self.assertEqual(second_v1, second_v2)
                self.assertEqual(second_v1, cross_replay)
                with self.assertRaises(CorpusQueryError) as wrong_pair:
                    v2.pair(
                        snapshot,
                        "en",
                        "ja",
                        limit=2,
                        cursor=first_v1["next_cursor"],
                    )
                self.assertEqual(wrong_pair.exception.code, "cursor_invalid")
                with self.assertRaises(CorpusQueryError) as wrong_query:
                    v2.prefix_title(
                        snapshot,
                        "en",
                        "w",
                        limit=2,
                        cursor=first_v1["next_cursor"],
                    )
                self.assertEqual(wrong_query.exception.code, "cursor_invalid")
                self.assertEqual(
                    list(v1.legacy.identity_rows()), list(v2.legacy.identity_rows())
                )
                self.assertEqual(v1.status(), v2.status())
                self.assertEqual(v1.query_plan_audit(), v2.query_plan_audit())
                self.assertTrue(v1.query_plan_audit()["ok"])
            finally:
                v1.close()
                v2.close()

            def entry_stats(directory):
                connection = sqlite3.connect(str(directory / "index.sqlite3"))
                try:
                    return tuple(
                        int(value)
                        for value in connection.execute(
                            "SELECT COALESCE(SUM(payload),0),COALESCE(SUM(pgsize),0) "
                            "FROM dbstat WHERE name='entries'"
                        ).fetchone()
                    )
                finally:
                    connection.close()

            v1_payload, v1_pages = entry_stats(v1_directory)
            v2_payload, v2_pages = entry_stats(v2_directory)
            self.assertLess(v2_payload, v1_payload)
            self.assertLessEqual(v2_pages, v1_pages)
            self.assertGreater(v1_payload - v2_payload, v1_receipt["row_count"] * 100)
            corpus.close()

    def test_compact_v2_receipt_and_database_are_deterministic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, first_corpus, _, first, first_directory = self._build(
                root / "first", QUERY_STORAGE_PROFILE_V2
            )
            _, second_corpus, _, second, second_directory = self._build(
                root / "second", QUERY_STORAGE_PROFILE_V2
            )
            try:
                self.assertEqual(first, second)
                self.assertEqual(
                    (first_directory / "index.sqlite3").read_bytes(),
                    (second_directory / "index.sqlite3").read_bytes(),
                )
            finally:
                first_corpus.close()
                second_corpus.close()

    def test_compact_v2_address_and_existing_final_bind_profile_and_slice(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal, v1_receipt, v1_directory, v2_receipt, v2_directory = (
                self._build_profile_pair(root)
            )
            try:
                profile_digest = v2_receipt["storage_profile_sha256"]
                self.assertIn(profile_digest, v2_directory.parts)
                self.assertEqual(
                    legacy_query_receipt_path(state, v2_receipt),
                    corpus.state_root
                    / "receipts"
                    / "query"
                    / "v2"
                    / "profiles"
                    / "sha256"
                    / profile_digest[:2]
                    / profile_digest
                    / (v2_receipt["stable_content_sha256"] + ".json"),
                )

                alternate_profile = "f" * 64
                alternate_receipt = copy.deepcopy(v2_receipt)
                alternate_receipt["storage_profile_sha256"] = alternate_profile
                alternate_receipt["receipt_sha256"] = hashlib.sha256(
                    canonical_json(
                        {
                            key: item
                            for key, item in alternate_receipt.items()
                            if key != "receipt_sha256"
                        }
                    ).encode("utf-8")
                ).hexdigest()
                with mock.patch.object(
                    corpus_query_module,
                    "_storage_profile_sha256",
                    return_value=alternate_profile,
                ):
                    alternate_directory = legacy_query_index_directory(
                        state, alternate_receipt
                    )
                    alternate_external = legacy_query_receipt_path(
                        state, alternate_receipt
                    )
                self.assertNotEqual(alternate_directory, v2_directory)
                self.assertNotEqual(
                    alternate_external,
                    legacy_query_receipt_path(state, v2_receipt),
                )
                self.assertIn(alternate_profile, alternate_directory.parts)
                self.assertIn(alternate_profile, alternate_external.parts)

                shutil.rmtree(v2_directory)
                shutil.copytree(v1_directory, v2_directory)
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        storage_profile=QUERY_STORAGE_PROFILE_V2,
                    ).build()
                self.assertEqual(rejected.exception.code, "query_index_conflict")

                shutil.rmtree(v2_directory)
                rebuilt = LegacyQueryIndexBuilder(
                    state,
                    corpus,
                    seal,
                    storage_profile=QUERY_STORAGE_PROFILE_V2,
                ).build()
                self.assertEqual(rebuilt, v2_receipt)

                alternate_seal = copy.deepcopy(seal)
                alternate_seal["stable_content"]["registry"][
                    "registry_id"
                ] += "-alternate"
                alternate_stable = hashlib.sha256(
                    canonical_json(alternate_seal["stable_content"]).encode("utf-8")
                ).hexdigest()
                alternate_seal["stable_content_sha256"] = alternate_stable
                alternate_seal["custody"][
                    "stable_content_sha256"
                ] = alternate_stable
                alternate_seal["custody_receipt_sha256"] = hashlib.sha256(
                    canonical_json(alternate_seal["custody"]).encode("utf-8")
                ).hexdigest()
                alternate_seal["receipt_sha256"] = hashlib.sha256(
                    canonical_json(
                        {
                            key: item
                            for key, item in alternate_seal.items()
                            if key != "receipt_sha256"
                        }
                    ).encode("utf-8")
                ).hexdigest()
                other_receipt = LegacyQueryIndexBuilder(
                    state,
                    corpus,
                    alternate_seal,
                    storage_profile=QUERY_STORAGE_PROFILE_V2,
                ).build()
                other_directory = legacy_query_index_directory(state, other_receipt)
                self.assertNotEqual(other_directory, v2_directory)

                shutil.rmtree(v2_directory)
                shutil.copytree(other_directory, v2_directory)
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        storage_profile=QUERY_STORAGE_PROFILE_V2,
                    ).build()
                self.assertEqual(rejected.exception.code, "query_index_conflict")
            finally:
                corpus.close()

    def test_compact_v2_rejects_source_invariant_drift(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, corpus, seal = self._sealed_corpus(Path(temporary))
            connection = corpus.connect()
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute("DROP TRIGGER source_rows_no_update")
            connection.execute(
                "UPDATE source_rows SET namespace_status='tampered_namespace' "
                "WHERE source_row_id=(SELECT source_row_id FROM source_rows ORDER BY source_row_id LIMIT 1)"
            )
            connection.commit()
            with mock.patch.object(corpus, "connect", return_value=connection):
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        storage_profile=QUERY_STORAGE_PROFILE_V2,
                    ).build()
            self.assertEqual(rejected.exception.code, "query_invariant_mismatch")
            corpus.close()

    def test_compact_v2_rejects_rehashed_metadata_policy_tamper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal, receipt, directory = self._build(
                root / "source", QUERY_STORAGE_PROFILE_V2
            )
            tampered = root / "tampered-index"
            shutil.copytree(directory, tampered)
            database = tampered / "index.sqlite3"
            connection = sqlite3.connect(str(database))
            try:
                connection.execute(
                    "UPDATE metadata SET value=? WHERE key='invariant_policy'",
                    (canonical_json({"schema": "tampered"}),),
                )
                connection.commit()
            finally:
                connection.close()
            value = copy.deepcopy(receipt)
            raw = database.read_bytes()
            value["database_bytes"] = len(raw)
            value["database_sha256"] = hashlib.sha256(raw).hexdigest()
            value["receipt_sha256"] = hashlib.sha256(
                canonical_json(
                    {key: item for key, item in value.items() if key != "receipt_sha256"}
                ).encode("utf-8")
            ).hexdigest()
            (tampered / "receipt.json").write_text(
                canonical_json(value) + "\n", encoding="utf-8"
            )
            with self.assertRaises(CorpusQueryError) as rejected:
                LegacySnapshotIndex(tampered)
            self.assertEqual(rejected.exception.code, "query_metadata_invalid")
            corpus.close()

    def test_compact_v2_rejects_rehashed_receipt_schema_and_layout_tamper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal, receipt, directory = self._build(
                root / "source", QUERY_STORAGE_PROFILE_V2
            )
            try:
                truth_tamper = root / "truth-tamper"
                shutil.copytree(directory, truth_tamper)
                truth_receipt = copy.deepcopy(receipt)
                truth_receipt["coverage_truth"] = "tampered"
                self._write_receipt(truth_tamper, truth_receipt)
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(truth_tamper)
                self.assertEqual(rejected.exception.code, "query_receipt_invalid")

                coverage_tamper = root / "coverage-tamper"
                shutil.copytree(directory, coverage_tamper)
                coverage_receipt = copy.deepcopy(receipt)
                coverage_receipt["coverage_sha256"] = "a" * 64
                self._write_receipt(coverage_tamper, coverage_receipt)
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(coverage_tamper)
                self.assertEqual(rejected.exception.code, "query_metadata_invalid")

                schema_tamper = root / "schema-tamper"
                shutil.copytree(directory, schema_tamper)
                connection = sqlite3.connect(str(schema_tamper / "index.sqlite3"))
                try:
                    connection.execute("DROP INDEX entries_exact_idx")
                    connection.execute(
                        "CREATE INDEX entries_exact_idx ON entries("
                        "snapshot_id,source_language,target_language,source_sha256,"
                        "source_bytes COLLATE BINARY,row_id)"
                    )
                    connection.commit()
                finally:
                    connection.close()
                schema_receipt = copy.deepcopy(receipt)
                self._bind_receipt_to_database(
                    schema_tamper, schema_receipt, bind_schema=True
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(schema_tamper)
                self.assertEqual(rejected.exception.code, "query_receipt_invalid")

                layout_tamper = root / "layout-tamper"
                shutil.copytree(directory, layout_tamper)
                (layout_tamper / "unexpected-member").write_text(
                    "closed layout", encoding="utf-8"
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(layout_tamper)
                self.assertEqual(rejected.exception.code, "index_layout_invalid")

                invalid_claim = copy.deepcopy(receipt)
                invalid_claim["row_count"] += 1
                with self.assertRaises(CorpusQueryError) as rejected:
                    legacy_query_index_directory(state, invalid_claim)
                self.assertEqual(rejected.exception.code, "query_receipt_invalid")

                for field, boolean_value in (
                    ("sqlite_user_version", True),
                    ("discovery_eligible_rows", False),
                ):
                    boolean_claim = copy.deepcopy(receipt)
                    boolean_claim[field] = boolean_value
                    boolean_claim["receipt_sha256"] = hashlib.sha256(
                        canonical_json(
                            {
                                key: item
                                for key, item in boolean_claim.items()
                                if key != "receipt_sha256"
                            }
                        ).encode("utf-8")
                    ).hexdigest()
                    with self.assertRaises(CorpusQueryError) as rejected:
                        legacy_query_index_directory(state, boolean_claim)
                    self.assertEqual(
                        rejected.exception.code, "query_receipt_invalid"
                    )

                for field, invalid_value in (
                    ("sqlite_application_id", float(receipt["sqlite_application_id"])),
                    ("languages", [[]]),
                ):
                    invalid_type_claim = copy.deepcopy(receipt)
                    invalid_type_claim[field] = invalid_value
                    invalid_type_claim["receipt_sha256"] = hashlib.sha256(
                        canonical_json(
                            {
                                key: item
                                for key, item in invalid_type_claim.items()
                                if key != "receipt_sha256"
                            }
                        ).encode("utf-8")
                    ).hexdigest()
                    with self.assertRaises(CorpusQueryError) as rejected:
                        legacy_query_index_directory(state, invalid_type_claim)
                    self.assertEqual(
                        rejected.exception.code, "query_receipt_invalid"
                    )

                with self.assertRaises(CorpusQueryError) as rejected:
                    legacy_query_index_directory(state, {"schema": float("nan")})
                self.assertEqual(rejected.exception.code, "query_receipt_invalid")

                policy_type_tamper = root / "policy-type-tamper"
                shutil.copytree(directory, policy_type_tamper)
                policy_type_receipt = copy.deepcopy(receipt)
                policy_type_receipt["invariant_policy"][
                    "discovery_eligible"
                ] = 0
                self._write_receipt(policy_type_tamper, policy_type_receipt)
                with self.assertRaises(CorpusQueryError) as rejected:
                    legacy_query_index_directory(state, policy_type_receipt)
                self.assertEqual(
                    rejected.exception.code, "query_invariant_invalid"
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(policy_type_tamper)
                self.assertEqual(
                    rejected.exception.code, "query_invariant_invalid"
                )
            finally:
                corpus.close()

    def test_compact_v2_publication_recovers_before_and_after_rename(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal = self._sealed_corpus(root / "pre-rename")
            stable_digest = seal["stable_content_sha256"]
            builder = LegacyQueryIndexBuilder(
                state, corpus, seal, storage_profile=QUERY_STORAGE_PROFILE_V2
            )
            final = builder.root / stable_digest[:2] / stable_digest
            profile_digest = builder.storage_profile_sha256
            self.assertIsNotNone(profile_digest)
            external = (
                state
                / "receipts"
                / "query"
                / "v2"
                / "profiles"
                / "sha256"
                / profile_digest[:2]
                / profile_digest
                / (stable_digest + ".json")
            )
            try:
                with mock.patch.object(
                    corpus_query_module.os,
                    "replace",
                    side_effect=OSError("injected pre-rename interruption"),
                ):
                    with self.assertRaises(OSError):
                        builder.build()
                staging = state / "wikidict-query-core" / "staging"
                self.assertTrue(staging.is_dir())
                self.assertEqual(list(staging.iterdir()), [])
                self.assertFalse(final.exists())
                self.assertFalse(external.exists())
                recovered = builder.build()
                self.assertTrue(final.is_dir())
                self.assertTrue(external.is_file())
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )
            finally:
                corpus.close()

            state, corpus, seal = self._sealed_corpus(root / "post-rename")
            stable_digest = seal["stable_content_sha256"]
            builder = LegacyQueryIndexBuilder(
                state, corpus, seal, storage_profile=QUERY_STORAGE_PROFILE_V2
            )
            final = builder.root / stable_digest[:2] / stable_digest
            profile_digest = builder.storage_profile_sha256
            self.assertIsNotNone(profile_digest)
            external = (
                state
                / "receipts"
                / "query"
                / "v2"
                / "profiles"
                / "sha256"
                / profile_digest[:2]
                / profile_digest
                / (stable_digest + ".json")
            )
            original_write = corpus_query_module._write_json

            def interrupt_external(path, value, *, exclusive=False):
                candidate = Path(path)
                if (
                    candidate.parent.resolve() == external.parent.resolve()
                    and candidate.name.startswith("." + external.name + ".")
                ):
                    raise OSError("injected external-receipt interruption")
                return original_write(path, value, exclusive=exclusive)

            try:
                with mock.patch.object(
                    corpus_query_module, "_write_json", side_effect=interrupt_external
                ):
                    with self.assertRaises(OSError):
                        builder.build()
                self.assertTrue(final.is_dir())
                self.assertFalse(external.exists())
                recovered = builder.build()
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )

                external.write_text('{"partial":', encoding="utf-8")
                recovered = builder.build()
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )

                external.write_text('{"schema":NaN}', encoding="utf-8")
                recovered = builder.build()
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )

                external.unlink()
                receipt_temporary = external.with_name(
                    ".%s.%s.tmp"
                    % (external.name, recovered["receipt_sha256"])
                )
                receipt_temporary.write_text(
                    '{"schema":NaN}', encoding="utf-8"
                )
                recovered = builder.build()
                self.assertFalse(receipt_temporary.exists())
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )

                original_fsync_directory = corpus_query_module._fsync_directory
                interrupted = {"value": False}

                def interrupt_after_link(path):
                    if (
                        Path(path).resolve() == external.parent.resolve()
                        and external.exists()
                        and not interrupted["value"]
                    ):
                        interrupted["value"] = True
                        raise OSError("injected external-parent fsync interruption")
                    return original_fsync_directory(path)

                external.unlink()
                with mock.patch.object(
                    corpus_query_module,
                    "_fsync_directory",
                    side_effect=interrupt_after_link,
                ):
                    with self.assertRaises(OSError):
                        builder.build()
                self.assertTrue(interrupted["value"])
                recovered = builder.build()
                self.assertEqual(
                    json.loads(external.read_text(encoding="utf-8")), recovered
                )

                with mock.patch.object(
                    corpus_query_module,
                    "_fsync_file",
                    wraps=corpus_query_module._fsync_file,
                ) as fsync_file, mock.patch.object(
                    corpus_query_module,
                    "_fsync_directory",
                    wraps=corpus_query_module._fsync_directory,
                ) as fsync_directory:
                    self.assertEqual(builder.build(), recovered)
                self.assertTrue(
                    any(
                        Path(call.args[0]).resolve() == external.resolve()
                        for call in fsync_file.call_args_list
                    )
                )
                self.assertTrue(
                    any(
                        Path(call.args[0]).resolve() == external.parent.resolve()
                        for call in fsync_directory.call_args_list
                    )
                )

                v1_receipt = LegacyQueryIndexBuilder(state, corpus, seal).build()
                external.write_text(
                    canonical_json(v1_receipt) + "\n", encoding="utf-8"
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    builder.build()
                self.assertEqual(rejected.exception.code, "query_receipt_conflict")

                alternate_runtime_receipt = copy.deepcopy(recovered)
                alternate_runtime_receipt["sqlite_runtime"][
                    "library_version"
                ] += "-alternate"
                alternate_runtime_receipt[
                    "storage_profile_sha256"
                ] = corpus_query_module._storage_profile_sha256(
                    alternate_runtime_receipt["sqlite_runtime"]
                )
                alternate_runtime_receipt["receipt_sha256"] = hashlib.sha256(
                    canonical_json(
                        {
                            key: item
                            for key, item in alternate_runtime_receipt.items()
                            if key != "receipt_sha256"
                        }
                    ).encode("utf-8")
                ).hexdigest()
                external.write_text(
                    canonical_json(alternate_runtime_receipt) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    builder.build()
                self.assertEqual(rejected.exception.code, "query_receipt_conflict")

                external.unlink()
                receipt_temporary.write_text(
                    canonical_json(alternate_runtime_receipt) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    builder.build()
                self.assertEqual(rejected.exception.code, "query_receipt_conflict")
            finally:
                corpus.close()

    def test_restored_sidecar_replays_result_digest_and_tamper_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal, receipt, directory = self._build(root / "source")
            original = CorpusQueryCore(directory)
            snapshot = receipt["snapshot_id"]
            expected = original.prefix_title(snapshot, "en", "w", limit=3)
            original.close()

            restored = root / "restored-index"
            shutil.copytree(directory, restored)
            replay = CorpusQueryCore(restored)
            try:
                self.assertEqual(
                    replay.prefix_title(snapshot, "en", "w", limit=3)["result_sha256"],
                    expected["result_sha256"],
                )
            finally:
                replay.close()

            receipt_path = restored / "receipt.json"
            value = copy.deepcopy(receipt)
            value["row_count"] += 1
            receipt_path.write_text(
                json.dumps(value, sort_keys=True) + "\n", encoding="utf-8"
            )
            with self.assertRaises(CorpusQueryError):
                LegacySnapshotIndex(restored)
            corpus.close()


if __name__ == "__main__":
    unittest.main()
