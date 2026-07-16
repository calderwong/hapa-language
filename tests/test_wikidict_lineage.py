import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.corpus_query import LegacyQueryIndexBuilder
from hapa_language.full_data_backup import FullDataBackupManager
from hapa_language.wikidict_lineage import SnapshotLineageStore
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import SAMPLES, import_and_qa, make_slice_fixture


class WikidictLineageTests(unittest.TestCase):
    def _build(self, root, now):
        root.mkdir(parents=True, exist_ok=True)
        fixture = root / "fixture"
        fixture.mkdir()
        registry, contract = make_slice_fixture(fixture)
        state = root / "state"
        corpus, imported, qa, acquisition = import_and_qa(
            fixture, state, registry, contract, now
        )
        seal = WikidictSliceProjector(corpus, registry).seal(
            imported["import_run_id"], qa["qa_run_id"], acquisition
        )
        query = LegacyQueryIndexBuilder(state, corpus, seal).build()
        directory = (
            corpus.state_root
            / "wikidict-query-core"
            / "indexes"
            / "sha256"
            / query["stable_content_sha256"][:2]
            / query["stable_content_sha256"]
        )
        return corpus.state_root, corpus, query, directory

    def test_streamed_diff_preserves_versions_and_activation_is_reversible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_a, corpus_a, query_a, directory_a = self._build(
                root / "a", "2026-07-16T02:00:00.000Z"
            )
            with mock.patch.dict(SAMPLES, {"en": "waters"}, clear=False):
                state_b, corpus_b, query_b, directory_b = self._build(
                    root / "b", "2026-07-16T02:00:01.000Z"
                )

            lineage = SnapshotLineageStore(state_a)
            registration_a = lineage.register_legacy(directory_a)
            registration_b = lineage.register_legacy(directory_b)
            self.assertNotEqual(registration_a["snapshot_id"], registration_b["snapshot_id"])
            receipt = lineage.diff(registration_a["snapshot_id"], registration_b["snapshot_id"])
            self.assertEqual(receipt, lineage.diff(registration_a["snapshot_id"], registration_b["snapshot_id"]))
            self.assertEqual(receipt["comparison"], "stable_identity_row_diff")
            self.assertGreater(receipt["counts"]["changed"], 0)
            self.assertGreater(receipt["counts"]["unchanged"], 0)
            self.assertEqual(receipt["counts"]["conflicted"], 0)
            self.assertTrue(
                all(
                    event["version_lineage"] == "unchanged_identity_new_evidence_version"
                    for event in receipt["samples"]
                    if event["status"] == "changed"
                )
            )
            self.assertFalse(receipt["prior_snapshot_deleted"])
            self.assertTrue(lineage.verify_diff(receipt)["row_comparison_performed"])

            identity = directory_a
            from hapa_language.corpus_query import CorpusQueryCore

            core = CorpusQueryCore(directory_a)
            try:
                row_id = core.exact_title(query_a["snapshot_id"], "en", "water")["items"][0][
                    "identity"
                ]
            finally:
                core.close()
            resolution = lineage.resolve_evidence(query_a["snapshot_id"], row_id)
            self.assertEqual(resolution["status"], "resolved_historical_source_row")

            manager = FullDataBackupManager(state_a, reserve_bytes=0)
            backup_path = root / "full-data-v3"
            manager.create(
                backup_path,
                operation_id="lineage-safety",
                storage_intent="same_device",
                copy_strategy="byte_copy",
            )
            verification = manager.verify(backup_path)
            self.assertTrue(verification["ok"])
            restore = manager.restore(backup_path, root / "restore-drill", offline=True)
            self.assertTrue(restore["ok"])
            proof_a = lineage.make_activation_safety_proof(
                query_a["snapshot_id"], verification, restore
            )
            proof_b = lineage.make_activation_safety_proof(
                query_b["snapshot_id"], verification, restore
            )
            active_a = lineage.activate(
                query_a["snapshot_id"],
                reason_code="initial_verified_activation",
                safety_proof=proof_a,
                expected_previous_snapshot_id=None,
            )
            self.assertEqual(lineage.active(), active_a)
            active_b = lineage.activate(
                query_b["snapshot_id"],
                reason_code="verified_snapshot_refresh",
                safety_proof=proof_b,
                expected_previous_snapshot_id=query_a["snapshot_id"],
            )
            self.assertEqual(active_b["previous_snapshot_id"], query_a["snapshot_id"])
            rolled_back = lineage.rollback(
                safety_proof=proof_a,
                expected_active_snapshot_id=query_b["snapshot_id"],
            )
            self.assertEqual(rolled_back["snapshot_id"], query_a["snapshot_id"])
            self.assertEqual(rolled_back["reason_code"], "rollback_after_regression")
            corpus_a.close()
            corpus_b.close()


if __name__ == "__main__":
    unittest.main()
