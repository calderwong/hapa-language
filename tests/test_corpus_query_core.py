import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from hapa_language.corpus_query import (
    CorpusQueryCore,
    CorpusQueryError,
    LegacyQueryIndexBuilder,
    LegacySnapshotIndex,
    persist_current_snapshot_debt,
)
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


class CorpusQueryCoreTests(unittest.TestCase):
    def _build(self, root):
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
        receipt = LegacyQueryIndexBuilder(state, corpus, seal).build()
        directory = (
            state
            / "wikidict-query-core"
            / "indexes"
            / "sha256"
            / receipt["stable_content_sha256"][:2]
            / receipt["stable_content_sha256"]
        )
        return state, corpus, seal, receipt, directory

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

                neighborhood = core.neighborhood(snapshot, "en", "water")
                self.assertGreaterEqual(neighborhood["count"], 3)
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
                persisted = persist_current_snapshot_debt(
                    state, {"ok": False, "result": "insufficient_capacity"}
                )
                self.assertEqual(persisted["status"], "capacity_blocked")
                self.assertTrue(Path(persisted["receipt_path"]).is_file())
                blocked = CorpusQueryCore(
                    directory,
                    current_capacity_receipt={"ok": False, "result": "insufficient_capacity"},
                )
                try:
                    self.assertEqual(blocked.status()["current"]["status"], "capacity_blocked")
                finally:
                    blocked.close()
            finally:
                core.close()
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
