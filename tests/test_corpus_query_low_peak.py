import copy
import hashlib
import inspect
import multiprocessing
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import hapa_language.corpus_query as corpus_query_module
from hapa_language.corpus import ReadOnlyCorpusStore
from hapa_language.corpus_query import (
    CorpusQueryCore,
    CorpusQueryError,
    LegacyQueryIndexBuilder,
    LegacySnapshotIndex,
    QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
    QUERY_BUILD_STRATEGY_LOW_PEAK,
    QUERY_RECEIPT_SCHEMA_V1,
    QUERY_RECEIPT_SCHEMA_V2,
    QUERY_RECEIPT_SCHEMA_V3,
    QUERY_RECEIPT_SCHEMA_V4,
    QUERY_STORAGE_PROFILE_V1,
    QUERY_STORAGE_PROFILE_V2,
    legacy_query_index_directory,
    legacy_query_receipt_path,
)
from hapa_language.events import canonical_json
from hapa_language.corpus_query_parity import (
    _managed_allocations,
    _writable_process_allocations,
)
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


def _terminated_low_peak_build_worker(
    source_state_text,
    source_database_text,
    output_state_text,
    seal,
    marker_text,
):
    """Leave a real partial-index transaction behind for restart recovery."""

    source = ReadOnlyCorpusStore(
        Path(source_state_text), database_path=Path(source_database_text)
    )
    original = corpus_query_module._build_low_peak_indexes

    def block_after_first_index(connection, progress):
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(corpus_query_module._LOW_PEAK_INDEX_DEFINITIONS[0][1])
        progress()
        marker = Path(marker_text)
        with marker.open("xb") as handle:
            handle.write(b"partial-index-transaction-ready\n")
            handle.flush()
            os.fsync(handle.fileno())
        while True:
            time.sleep(0.1)

    corpus_query_module._build_low_peak_indexes = block_after_first_index
    try:
        LegacyQueryIndexBuilder(
            Path(output_state_text),
            source,
            seal,
            storage_profile=QUERY_STORAGE_PROFILE_V2,
            build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
        ).build()
    finally:
        corpus_query_module._build_low_peak_indexes = original
        source.close()


class CorpusQueryLowPeakTests(unittest.TestCase):
    def _sealed_corpus(self, root: Path, *, extra_duplicate_rows: int = 0):
        root.mkdir(parents=True, exist_ok=True)
        fixture = root / "fixture"
        fixture.mkdir()
        registry, contract = make_slice_fixture(
            fixture, extra_duplicate_rows=extra_duplicate_rows
        )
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

    @staticmethod
    def _measured_build_peak(
        state: Path,
        source: ReadOnlyCorpusStore,
        seal,
        strategy: str,
    ):
        state.mkdir()
        device = int(state.stat().st_dev)
        baseline = set(_writable_process_allocations(device))
        peak_bytes = 0

        def progress():
            nonlocal peak_bytes
            staging = state / "wikidict-query-core" / "staging"
            owned = _managed_allocations(staging) if staging.is_dir() else {}
            for identity, allocated in _writable_process_allocations(
                device
            ).items():
                if identity not in baseline:
                    owned[identity] = max(owned.get(identity, 0), allocated)
            peak_bytes = max(peak_bytes, sum(owned.values()))

        receipt = LegacyQueryIndexBuilder(
            state,
            source,
            seal,
            build_strategy=strategy,
            progress=progress,
        ).build()
        directory = legacy_query_index_directory(state, receipt)
        final_allocated = (
            int((directory / "index.sqlite3").stat().st_blocks) * 512
        )
        return receipt, peak_bytes, final_allocated

    def _build(
        self,
        root: Path,
        profile: str,
        strategy: str = QUERY_BUILD_STRATEGY_LOW_PEAK,
    ):
        state, corpus, seal = self._sealed_corpus(root)
        receipt = LegacyQueryIndexBuilder(
            state,
            corpus,
            seal,
            storage_profile=profile,
            build_strategy=strategy,
        ).build()
        return (
            state,
            corpus,
            seal,
            receipt,
            legacy_query_index_directory(state, receipt),
        )

    @staticmethod
    def _receipt_digest(value):
        return hashlib.sha256(
            canonical_json(
                {
                    key: item
                    for key, item in value.items()
                    if key != "receipt_sha256"
                }
            ).encode("utf-8")
        ).hexdigest()

    def test_default_contract_is_unchanged_and_low_peak_identity_cannot_collide(self):
        self.assertEqual(
            inspect.signature(LegacyQueryIndexBuilder.__init__)
            .parameters["build_strategy"]
            .default,
            QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
        )
        with tempfile.TemporaryDirectory() as temporary:
            state, corpus, seal = self._sealed_corpus(Path(temporary))
            try:
                with mock.patch.object(
                    corpus_query_module,
                    "_vacuum_legacy_index",
                    wraps=corpus_query_module._vacuum_legacy_index,
                ) as vacuum:
                    historical_v1 = LegacyQueryIndexBuilder(
                        state, corpus, seal
                    ).build()
                vacuum.assert_called_once()
                self.assertEqual(
                    historical_v1["schema"], QUERY_RECEIPT_SCHEMA_V1
                )
                self.assertNotIn("build_strategy", historical_v1)

                with mock.patch.object(
                    corpus_query_module,
                    "_vacuum_legacy_index",
                    side_effect=AssertionError("low-peak must not invoke VACUUM"),
                ), mock.patch.object(
                    corpus_query_module,
                    "_validate_low_peak_connection_policy",
                    wraps=corpus_query_module._validate_low_peak_connection_policy,
                ) as connection_policy:
                    low_peak_v1 = LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
                    ).build()
                connection_policy.assert_called_once()
                self.assertEqual(low_peak_v1["schema"], QUERY_RECEIPT_SCHEMA_V3)
                self.assertEqual(
                    low_peak_v1["build_strategy"]["strategy"],
                    QUERY_BUILD_STRATEGY_LOW_PEAK,
                )
                self.assertFalse(
                    low_peak_v1["build_strategy"]["vacuum_after_build"]
                )
                self.assertEqual(
                    low_peak_v1["build_strategy"]["index_creation_order"],
                    list(corpus_query_module._LOW_PEAK_INDEX_ORDER),
                )

                historical_directory = legacy_query_index_directory(
                    state, historical_v1
                )
                low_peak_directory = legacy_query_index_directory(
                    state, low_peak_v1
                )
                self.assertNotEqual(historical_directory, low_peak_directory)
                self.assertNotIn("low-peak", historical_directory.parts)
                self.assertIn("low-peak", low_peak_directory.parts)
                self.assertIn(
                    low_peak_v1["build_strategy_sha256"],
                    low_peak_directory.parts,
                )
                self.assertNotEqual(
                    legacy_query_receipt_path(state, historical_v1),
                    legacy_query_receipt_path(state, low_peak_v1),
                )

                historical_reader = LegacySnapshotIndex(historical_directory)
                low_peak_reader = LegacySnapshotIndex(low_peak_directory)
                try:
                    self.assertEqual(
                        historical_reader.storage_profile,
                        low_peak_reader.storage_profile,
                    )
                    self.assertEqual(
                        historical_reader.build_strategy,
                        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                    )
                    self.assertEqual(
                        low_peak_reader.build_strategy,
                        QUERY_BUILD_STRATEGY_LOW_PEAK,
                    )
                finally:
                    historical_reader.close()
                    low_peak_reader.close()

                with self.assertRaises(CorpusQueryError) as invalid:
                    LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        build_strategy="unregistered-low-peak-variant",
                    )
                self.assertEqual(invalid.exception.code, "build_strategy_invalid")
            finally:
                corpus.close()

    def test_low_peak_v1_v2_rebuild_receipts_and_database_bytes_are_deterministic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            built = {}
            corpora = []
            try:
                for profile in (
                    QUERY_STORAGE_PROFILE_V1,
                    QUERY_STORAGE_PROFILE_V2,
                ):
                    for label in ("first", "second"):
                        result = self._build(root / (profile + "-" + label), profile)
                        corpora.append(result[1])
                        built[(profile, label)] = result
                for profile, expected_schema in (
                    (QUERY_STORAGE_PROFILE_V1, QUERY_RECEIPT_SCHEMA_V3),
                    (QUERY_STORAGE_PROFILE_V2, QUERY_RECEIPT_SCHEMA_V4),
                ):
                    first = built[(profile, "first")]
                    second = built[(profile, "second")]
                    self.assertEqual(first[3]["schema"], expected_schema)
                    self.assertEqual(first[3], second[3])
                    self.assertEqual(
                        (first[4] / "index.sqlite3").read_bytes(),
                        (second[4] / "index.sqlite3").read_bytes(),
                    )
                    self.assertEqual(
                        first[3]["build_strategy_sha256"],
                        second[3]["build_strategy_sha256"],
                    )
                self.assertNotEqual(
                    built[(QUERY_STORAGE_PROFILE_V1, "first")][3][
                        "build_strategy_sha256"
                    ],
                    built[(QUERY_STORAGE_PROFILE_V2, "first")][3][
                        "build_strategy_sha256"
                    ],
                )
            finally:
                for corpus in corpora:
                    corpus.close()

    def test_low_peak_preserves_v1_v2_semantics_cursors_plans_and_schema(self):
        with tempfile.TemporaryDirectory() as temporary:
            state, corpus, seal = self._sealed_corpus(Path(temporary))
            built = {}
            cores = {}
            try:
                for profile in (
                    QUERY_STORAGE_PROFILE_V1,
                    QUERY_STORAGE_PROFILE_V2,
                ):
                    for strategy in (
                        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                        QUERY_BUILD_STRATEGY_LOW_PEAK,
                    ):
                        receipt = LegacyQueryIndexBuilder(
                            state,
                            corpus,
                            seal,
                            storage_profile=profile,
                            build_strategy=strategy,
                        ).build()
                        directory = legacy_query_index_directory(state, receipt)
                        built[(profile, strategy)] = (receipt, directory)
                        cores[(profile, strategy)] = CorpusQueryCore(directory)

                historical_v1 = built[
                    (
                        QUERY_STORAGE_PROFILE_V1,
                        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                    )
                ][0]
                historical_v2 = built[
                    (
                        QUERY_STORAGE_PROFILE_V2,
                        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                    )
                ][0]
                self.assertEqual(historical_v1["schema"], QUERY_RECEIPT_SCHEMA_V1)
                self.assertEqual(historical_v2["schema"], QUERY_RECEIPT_SCHEMA_V2)
                self.assertNotIn("build_strategy", historical_v1)
                self.assertNotIn("build_strategy", historical_v2)
                snapshot = historical_v1["snapshot_id"]
                calls = (
                    lambda core: core.exact_title(
                        snapshot, "en", "water", limit=20
                    ),
                    lambda core: core.prefix_title(
                        snapshot,
                        "en",
                        "wat",
                        target_language="ja",
                        limit=2,
                    ),
                    lambda core: core.neighborhood(
                        snapshot, "en", "water", limit=2
                    ),
                    lambda core: core.reciprocal(
                        snapshot, "en", "ja", "water", limit=2
                    ),
                    lambda core: core.cycle(
                        snapshot, ["en", "ja", "zh"], "water", limit=2
                    ),
                    lambda core: core.coverage(snapshot),
                    lambda core: core.health(snapshot),
                    lambda core: core.query_plan_audit(),
                )
                reference = cores[
                    (
                        QUERY_STORAGE_PROFILE_V1,
                        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                    )
                ]
                for call in calls:
                    expected = call(reference)
                    for core in cores.values():
                        self.assertEqual(call(core), expected)

                first = reference.pair(snapshot, "en", "it", limit=2)
                self.assertIsNotNone(first["next_cursor"])
                expected_second = reference.pair(
                    snapshot,
                    "en",
                    "it",
                    limit=2,
                    cursor=first["next_cursor"],
                )
                for core in cores.values():
                    self.assertEqual(
                        core.pair(
                            snapshot,
                            "en",
                            "it",
                            limit=2,
                            cursor=first["next_cursor"],
                        ),
                        expected_second,
                    )

                for profile in (
                    QUERY_STORAGE_PROFILE_V1,
                    QUERY_STORAGE_PROFILE_V2,
                ):
                    historical_directory = built[
                        (profile, QUERY_BUILD_STRATEGY_LEGACY_VACUUM)
                    ][1]
                    low_peak_directory = built[
                        (profile, QUERY_BUILD_STRATEGY_LOW_PEAK)
                    ][1]
                    historical_connection = sqlite3.connect(
                        str(historical_directory / "index.sqlite3")
                    )
                    low_peak_connection = sqlite3.connect(
                        str(low_peak_directory / "index.sqlite3")
                    )
                    try:
                        self.assertEqual(
                            corpus_query_module._schema_fingerprint(
                                historical_connection
                            ),
                            corpus_query_module._schema_fingerprint(
                                low_peak_connection
                            ),
                        )
                        low_peak_index_order = [
                            str(row[0])
                            for row in low_peak_connection.execute(
                                "SELECT name FROM sqlite_master "
                                "WHERE type='index' AND name NOT LIKE 'sqlite_%' "
                                "ORDER BY rootpage"
                            )
                        ]
                        self.assertEqual(
                            low_peak_index_order,
                            list(corpus_query_module._LOW_PEAK_INDEX_ORDER),
                        )
                    finally:
                        historical_connection.close()
                        low_peak_connection.close()
            finally:
                for core in cores.values():
                    core.close()
                corpus.close()

    def test_low_peak_partial_index_crash_cleans_stage_and_tamper_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal = self._sealed_corpus(root / "source")
            builder = LegacyQueryIndexBuilder(
                state,
                corpus,
                seal,
                storage_profile=QUERY_STORAGE_PROFILE_V2,
                build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
            )
            stable_digest = seal["stable_content_sha256"]
            final = builder.root / stable_digest[:2] / stable_digest

            def interrupted_index_build(connection, progress):
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    corpus_query_module._LOW_PEAK_INDEX_DEFINITIONS[0][1]
                )
                progress()
                raise KeyboardInterrupt("injected sequential-index interruption")

            try:
                with mock.patch.object(
                    corpus_query_module,
                    "_build_low_peak_indexes",
                    side_effect=interrupted_index_build,
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        builder.build()
                staging = state / "wikidict-query-core" / "staging"
                self.assertTrue(staging.is_dir())
                self.assertEqual(list(staging.iterdir()), [])
                self.assertFalse(final.exists())

                receipt = builder.build()
                directory = legacy_query_index_directory(state, receipt)
                self.assertEqual(directory, final)
                self.assertTrue(directory.is_dir())

                tampered_directory = root / "tampered"
                shutil.copytree(directory, tampered_directory)
                tampered = copy.deepcopy(receipt)
                tampered["build_strategy"]["vacuum_after_build"] = True
                tampered["build_strategy_sha256"] = hashlib.sha256(
                    canonical_json(tampered["build_strategy"]).encode("utf-8")
                ).hexdigest()
                tampered["receipt_sha256"] = self._receipt_digest(tampered)
                (tampered_directory / "receipt.json").write_text(
                    canonical_json(tampered) + "\n", encoding="utf-8"
                )
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacySnapshotIndex(tampered_directory)
                self.assertEqual(
                    rejected.exception.code, "query_build_strategy_invalid"
                )
            finally:
                corpus.close()

    def test_low_peak_process_death_reconciles_stage_before_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_state, corpus, seal = self._sealed_corpus(root / "source")
            source_database = corpus.path
            corpus.close()
            for suffix in ("-journal", "-shm", "-wal"):
                sidecar = Path(str(source_database) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            output_state = root / "output"
            output_state.mkdir()
            marker = root / "partial-index-ready"
            context = multiprocessing.get_context("spawn")
            process = context.Process(
                target=_terminated_low_peak_build_worker,
                args=(
                    str(source_state),
                    str(source_database),
                    str(output_state),
                    seal,
                    str(marker),
                ),
            )
            process.start()
            try:
                deadline = time.monotonic() + 20.0
                while (
                    not marker.exists()
                    and process.is_alive()
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.05)
                self.assertTrue(
                    marker.exists(),
                    "child did not reach its partial-index transaction "
                    "(exitcode=%r)" % process.exitcode,
                )
                staging = output_state / "wikidict-query-core" / "staging"
                stages = list(staging.glob(".query-stage-*"))
                self.assertEqual(len(stages), 1)
                self.assertTrue((stages[0] / "index.sqlite3").is_file())
            finally:
                if process.is_alive():
                    process.kill()
                process.join(10.0)
            self.assertFalse(process.is_alive())
            self.assertIsNotNone(process.exitcode)
            self.assertNotEqual(process.exitcode, 0)
            self.assertEqual(len(list(staging.glob(".query-stage-*"))), 1)

            source = ReadOnlyCorpusStore(
                source_state, database_path=source_database
            )
            try:
                receipt = LegacyQueryIndexBuilder(
                    output_state,
                    source,
                    seal,
                    storage_profile=QUERY_STORAGE_PROFILE_V2,
                    build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
                ).build()
            finally:
                source.close()
            self.assertEqual(list(staging.iterdir()), [])
            directory = legacy_query_index_directory(output_state, receipt)
            index = LegacySnapshotIndex(directory)
            try:
                self.assertEqual(index.receipt, receipt)
                self.assertEqual(
                    index.build_strategy, QUERY_BUILD_STRATEGY_LOW_PEAK
                )
            finally:
                index.close()

    def test_stale_stage_unknown_member_is_refused_and_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, seal = self._sealed_corpus(root / "source")
            staging = state / "wikidict-query-core" / "staging"
            staging.mkdir(parents=True)
            stale = staging / ".query-stage-operator-owned"
            stale.mkdir()
            unknown = stale / "do-not-delete.txt"
            unknown.write_bytes(b"not a query-builder artifact\n")
            try:
                with self.assertRaises(CorpusQueryError) as rejected:
                    LegacyQueryIndexBuilder(
                        state,
                        corpus,
                        seal,
                        build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
                    ).build()
                self.assertEqual(
                    rejected.exception.code, "query_staging_unsafe"
                )
                self.assertTrue(stale.is_dir())
                self.assertEqual(
                    unknown.read_bytes(), b"not a query-builder artifact\n"
                )
                self.assertEqual(list(staging.iterdir()), [stale])
            finally:
                corpus.close()

    def test_fixture_peak_accounting_observes_no_low_peak_regression(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_state, corpus, seal = self._sealed_corpus(
                root / "source", extra_duplicate_rows=5000
            )
            database = corpus.path
            corpus.close()
            for suffix in ("-journal", "-shm", "-wal"):
                sidecar = Path(str(database) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            source = ReadOnlyCorpusStore(
                source_state, database_path=database
            )
            try:
                historical = self._measured_build_peak(
                    root / "historical-output",
                    source,
                    seal,
                    QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
                )
                low_peak = self._measured_build_peak(
                    root / "low-peak-output",
                    source,
                    seal,
                    QUERY_BUILD_STRATEGY_LOW_PEAK,
                )
            finally:
                source.close()

            self.assertGreaterEqual(historical[1], historical[2])
            self.assertGreaterEqual(low_peak[1], low_peak[2])
            self.assertLessEqual(low_peak[1], historical[1])
            self.assertEqual(historical[0]["row_count"], low_peak[0]["row_count"])
            self.assertGreaterEqual(low_peak[0]["row_count"], 5000)
            self.assertEqual(
                historical[0]["index_content_sha256"],
                low_peak[0]["index_content_sha256"],
            )


if __name__ == "__main__":
    unittest.main()
