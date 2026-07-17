import copy
import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.corpus_query import (
    CurrentSnapshotIndex,
    LegacyQueryIndexBuilder,
    QUERY_STORAGE_PROFILE_V1,
    QUERY_STORAGE_PROFILE_V2,
    legacy_query_index_directory,
)
from hapa_language.full_data_backup import FullDataBackupError, FullDataBackupManager
from hapa_language.events import canonical_json
from hapa_language.wikidict_lineage import (
    SnapshotLineageError,
    SnapshotLineageStore,
    activation_safety_proof,
)
from hapa_language.wikidict_current_refresh import (
    CurrentRefreshBuilder,
    snapshot_directory,
)
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import SAMPLES, import_and_qa, make_slice_fixture
from tests.test_wikidict_current_refresh import acquire_fixture


class WikidictLineageTests(unittest.TestCase):
    def _build(self, root, now, storage_profile=QUERY_STORAGE_PROFILE_V1):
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
        query = LegacyQueryIndexBuilder(
            state, corpus, seal, storage_profile=storage_profile
        ).build()
        directory = legacy_query_index_directory(corpus.state_root, query)
        return corpus.state_root, corpus, query, directory

    def test_external_legacy_registration_cannot_claim_restorable_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, _query, _directory = self._build(
                root / "local", "2026-07-16T02:00:00.000Z"
            )
            _external_state, external_corpus, _external_query, external_directory = (
                self._build(root / "external", "2026-07-16T02:00:01.000Z")
            )
            try:
                SnapshotLineageStore(state).register_legacy(external_directory)
                manager = FullDataBackupManager(
                    state,
                    reserve_bytes=0,
                    capacity_control_root=root / "capacity-control",
                )
                with self.assertRaises(FullDataBackupError) as blocked:
                    manager.create(
                        root / "unsafe-external-cut",
                        operation_id="external-provider-is-not-restorable",
                        storage_intent="same_device",
                        copy_strategy="byte_copy",
                    )
                self.assertEqual(
                    blocked.exception.code, "legacy_query_registration_invalid"
                )
            finally:
                corpus.close()
                external_corpus.close()

    def test_streamed_diff_preserves_versions_and_activation_is_reversible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_a, corpus_a, query_a, directory_a = self._build(
                root / "a", "2026-07-16T02:00:00.000Z"
            )
            with mock.patch.dict(SAMPLES, {"en": "waters"}, clear=False):
                state_b, corpus_b, query_b, directory_b = self._build(
                    root / "b",
                    "2026-07-16T02:00:01.000Z",
                    QUERY_STORAGE_PROFILE_V2,
                )

            lineage = SnapshotLineageStore(state_a)
            registration_a = lineage.register_legacy(directory_a)
            # Full-data recovery only accepts restorable state-relative
            # providers.  Import the second immutable provider into the same
            # content-addressed custody before registration.
            local_directory_b = legacy_query_index_directory(state_a, query_b)
            local_directory_b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(directory_b, local_directory_b)
            registration_b = lineage.register_legacy(local_directory_b)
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

            manager = FullDataBackupManager(
                state_a,
                reserve_bytes=0,
                capacity_control_root=root / "capacity-control",
            )
            backup_path = root / "full-data-v3"
            manager.create(
                backup_path,
                operation_id="lineage-safety",
                storage_intent="same_device",
                copy_strategy="byte_copy",
            )
            verification = manager.verify(backup_path)
            self.assertTrue(verification["ok"])
            self.assertEqual(
                verification["legacy_query_audit"]["registered_snapshot_count"],
                2,
            )
            restore = manager.restore(backup_path, root / "restore-drill", offline=True)
            self.assertTrue(restore["ok"])
            self.assertEqual(
                restore["legacy_query_audit"],
                verification["legacy_query_audit"],
            )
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

    def test_current_provider_closure_restores_queries_and_binds_activation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, corpus, legacy_receipt, legacy_directory = self._build(
                root / "live", "2026-07-16T02:00:00.000Z"
            )
            _vault, artifact_receipts, _transport = acquire_fixture(state)
            current_receipt = CurrentRefreshBuilder(state).build(
                artifact_receipts, synthetic_fixture=True
            )
            current_directory = snapshot_directory(
                state, current_receipt["semantic_digest"]
            )

            lineage = SnapshotLineageStore(state)
            legacy_registration = lineage.register_legacy(legacy_directory)
            current_registration = lineage.register_current(current_directory)
            manager = FullDataBackupManager(
                state,
                reserve_bytes=0,
                capacity_control_root=root / "capacity-control",
            )
            backup_path = root / "full-data-current-v3"
            created = manager.create(
                backup_path,
                operation_id="current-provider-safety",
                storage_intent="same_device",
                copy_strategy="byte_copy",
            )
            self.assertTrue(created["ok"])
            verification = manager.verify(backup_path)
            self.assertTrue(verification["ok"])
            audit = verification["current_refresh_audit"]
            legacy_audit = verification["legacy_query_audit"]
            self.assertEqual(legacy_audit["status"], "included")
            self.assertEqual(legacy_audit["registered_snapshot_count"], 1)
            self.assertEqual(len(legacy_audit["snapshots"][0]["provider_members"]), 2)
            self.assertEqual(audit["status"], "included")
            self.assertEqual(audit["registered_snapshot_count"], 1)
            self.assertEqual(audit["synthetic_snapshot_count"], 1)
            self.assertEqual(audit["production_snapshot_count"], 0)
            self.assertEqual(audit["acquisition_receipt_count"], 18)
            self.assertEqual(audit["object_count"], 18)
            selected = audit["snapshots"][0]
            self.assertEqual(
                selected["snapshot_id"], current_registration["snapshot_id"]
            )
            self.assertEqual(
                selected["vi_ko_query_oracle"]["vi>ko"]["total_rows"], 1
            )
            self.assertEqual(
                selected["vi_ko_query_oracle"]["ko>vi"]["total_rows"], 1
            )
            self.assertEqual(len(selected["provider_members"]), 38)

            coherently_rehashed = root / "coherently-rehashed-current-v3"
            shutil.copytree(backup_path, coherently_rehashed)
            database_member = next(
                item
                for item in selected["provider_members"]
                if item["scope"] == "current_refresh_snapshot_database"
            )
            tampered_database = (
                coherently_rehashed / "members" / database_member["path"]
            )
            writer = sqlite3.connect(str(tampered_database))
            writer.execute(
                "UPDATE topic_edges SET target_title=? "
                "WHERE source_language='vi' AND target_language='ko'",
                (sqlite3.Binary(b"forged-restored-title"),),
            )
            writer.commit()
            writer.close()
            tampered_sha = hashlib.sha256(tampered_database.read_bytes()).hexdigest()
            manifest_path = coherently_rehashed / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for member in manifest["members"]:
                if member["path"] == database_member["path"]:
                    member["sha256"] = tampered_sha
            for snapshot in manifest["current_refresh_closure"]["snapshots"]:
                for member in snapshot["provider_members"]:
                    if member["path"] == database_member["path"]:
                        member["sha256"] = tampered_sha
            closure = dict(manifest["current_refresh_closure"])
            closure.pop("closure_sha256")
            manifest["current_refresh_closure"]["closure_sha256"] = hashlib.sha256(
                canonical_json(closure).encode("utf-8")
            ).hexdigest()
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            manifest_path.write_bytes(manifest_bytes)
            (coherently_rehashed / "manifest.sha256").write_text(
                hashlib.sha256(manifest_bytes).hexdigest() + "\n", encoding="ascii"
            )
            tampered_verification = manager.verify(coherently_rehashed)
            self.assertFalse(tampered_verification["ok"])
            self.assertEqual(
                tampered_verification["errors"][0]["error"],
                "current_provider_invalid",
            )

            coherently_rehashed_legacy = root / "coherently-rehashed-legacy-v3"
            shutil.copytree(backup_path, coherently_rehashed_legacy)
            legacy_database_member = next(
                item
                for item in legacy_audit["snapshots"][0]["provider_members"]
                if item["scope"] == "legacy_query_snapshot_database"
            )
            tampered_legacy_database = (
                coherently_rehashed_legacy
                / "members"
                / legacy_database_member["path"]
            )
            tampered_legacy_database.chmod(0o600)
            writer = sqlite3.connect(str(tampered_legacy_database))
            writer.execute(
                "UPDATE entries SET source_path='forged/source/path' "
                "WHERE row_id=(SELECT row_id FROM entries ORDER BY row_id LIMIT 1)"
            )
            writer.commit()
            writer.close()
            tampered_sha = hashlib.sha256(
                tampered_legacy_database.read_bytes()
            ).hexdigest()
            manifest_path = coherently_rehashed_legacy / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for member in manifest["members"]:
                if member["path"] == legacy_database_member["path"]:
                    member["sha256"] = tampered_sha
            for snapshot in manifest["legacy_query_closure"]["snapshots"]:
                for member in snapshot["provider_members"]:
                    if member["path"] == legacy_database_member["path"]:
                        member["sha256"] = tampered_sha
            closure = dict(manifest["legacy_query_closure"])
            closure.pop("closure_sha256")
            manifest["legacy_query_closure"]["closure_sha256"] = hashlib.sha256(
                canonical_json(closure).encode("utf-8")
            ).hexdigest()
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            manifest_path.write_bytes(manifest_bytes)
            (coherently_rehashed_legacy / "manifest.sha256").write_text(
                hashlib.sha256(manifest_bytes).hexdigest() + "\n", encoding="ascii"
            )
            tampered_legacy_verification = manager.verify(
                coherently_rehashed_legacy
            )
            self.assertFalse(tampered_legacy_verification["ok"])
            self.assertEqual(
                tampered_legacy_verification["errors"][0]["error"],
                "legacy_query_provider_invalid",
            )

            restore = manager.restore(
                backup_path, root / "restore-current-drill", offline=True
            )
            self.assertTrue(restore["ok"])
            self.assertEqual(restore["current_refresh_audit"], audit)
            restored_lineage = SnapshotLineageStore(Path(restore["path"]))
            restored_provider = restored_lineage.open_snapshot(
                current_registration["snapshot_id"]
            )
            self.assertIsInstance(restored_provider, CurrentSnapshotIndex)
            try:
                self.assertEqual(
                    int(
                        restored_provider.connection.execute(
                            "SELECT COUNT(*) FROM topic_edges "
                            "WHERE source_language='vi' AND target_language='ko'"
                        ).fetchone()[0]
                    ),
                    1,
                )
                self.assertEqual(
                    int(
                        restored_provider.connection.execute(
                            "SELECT COUNT(*) FROM topic_edges "
                            "WHERE source_language='ko' AND target_language='vi'"
                        ).fetchone()[0]
                    ),
                    1,
                )
            finally:
                restored_provider.close()

            missing_provider = copy.deepcopy(verification)
            missing_provider.pop("current_refresh_audit")
            with self.assertRaises(SnapshotLineageError) as missing:
                lineage.make_activation_safety_proof(
                    current_registration["snapshot_id"], missing_provider, restore
                )
            self.assertEqual(missing.exception.code, "activation_current_restore_unproven")

            legacy_proof = lineage.make_activation_safety_proof(
                legacy_registration["snapshot_id"], verification, restore
            )
            current_proof = lineage.make_activation_safety_proof(
                current_registration["snapshot_id"], verification, restore
            )
            self.assertEqual(
                current_proof["current_refresh_closure_sha256"],
                audit["closure_sha256"],
            )
            self.assertEqual(
                len(current_proof["provider_backup_members"]), 38
            )
            self.assertEqual(
                legacy_proof["legacy_query_closure_sha256"],
                legacy_audit["closure_sha256"],
            )
            self.assertEqual(len(legacy_proof["provider_backup_members"]), 2)
            weak_legacy_proof = activation_safety_proof(
                legacy_registration["snapshot_id"],
                verification,
                restore,
                registration_receipt_sha256=legacy_proof[
                    "registration_receipt_sha256"
                ],
                registration_member_sha256=legacy_proof[
                    "registration_member_sha256"
                ],
            )
            with self.assertRaises(SnapshotLineageError) as weak_legacy_activation:
                lineage.activate(
                    legacy_registration["snapshot_id"],
                    reason_code="initial_verified_activation",
                    safety_proof=weak_legacy_proof,
                    expected_previous_snapshot_id=None,
                )
            self.assertEqual(
                weak_legacy_activation.exception.code,
                "activation_legacy_provider_unproven",
            )
            lineage.activate(
                legacy_receipt["snapshot_id"],
                reason_code="initial_verified_activation",
                safety_proof=legacy_proof,
                expected_previous_snapshot_id=None,
            )
            registration_only_proof = activation_safety_proof(
                current_registration["snapshot_id"],
                verification,
                restore,
                registration_receipt_sha256=current_proof[
                    "registration_receipt_sha256"
                ],
                registration_member_sha256=current_proof[
                    "registration_member_sha256"
                ],
            )
            with self.assertRaises(SnapshotLineageError) as weak_activation:
                lineage.activate(
                    current_registration["snapshot_id"],
                    reason_code="verified_snapshot_refresh",
                    safety_proof=registration_only_proof,
                    expected_previous_snapshot_id=legacy_registration[
                        "snapshot_id"
                    ],
                )
            self.assertEqual(
                weak_activation.exception.code,
                "activation_current_provider_unproven",
            )
            current_pointer = lineage.activate(
                current_registration["snapshot_id"],
                reason_code="verified_snapshot_refresh",
                safety_proof=current_proof,
                expected_previous_snapshot_id=legacy_registration["snapshot_id"],
            )
            self.assertEqual(
                current_pointer["snapshot_id"], current_registration["snapshot_id"]
            )
            rolled_back = lineage.rollback(
                safety_proof=legacy_proof,
                expected_active_snapshot_id=current_registration["snapshot_id"],
            )
            self.assertEqual(
                rolled_back["snapshot_id"], legacy_registration["snapshot_id"]
            )
            corpus.close()


if __name__ == "__main__":
    unittest.main()
