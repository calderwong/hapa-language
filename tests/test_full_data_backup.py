import hashlib
import inspect
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.artifacts import ArtifactStore, _record_digest
from hapa_language.backup import BackupManager
from hapa_language.capacity_reservations import (
    CapacityReservation,
    CapacityReservationCoordinator,
    CapacityReservationError,
)
from hapa_language.corpus import CorpusStore
from hapa_language.corpus_query import (
    CorpusQueryCore,
    LegacyQueryIndexBuilder,
    LegacySnapshotIndex,
    QUERY_BUILD_STRATEGY_LOW_PEAK,
    QUERY_RECEIPT_SCHEMA_V3,
    QUERY_RECEIPT_SCHEMA_V4,
    QUERY_STORAGE_PROFILE_V1,
    QUERY_STORAGE_PROFILE_V2,
    legacy_query_index_directory,
)
from hapa_language.events import canonical_json
from hapa_language.full_data_backup import (
    ABSOLUTE_MAX_LOGICAL_BYTES,
    DEFAULT_MAX_LOGICAL_BYTES,
    DEFAULT_RESERVE_BYTES,
    FULL_DATA_BACKUP_FORMAT,
    FullDataBackupError,
    FullDataBackupManager,
    _hash_file,
)
from hapa_language.opportunity_evidence import (
    OpportunityEvidenceIndex,
    make_alignment_edge_record,
    make_entity_profile,
    make_fixture_source_binding,
    make_lexical_sense_record,
    make_usage_evidence_record,
)
from hapa_language.opportunity_registry import (
    ACTION_SCHEMA,
    OpportunityDecisionRegistry,
    stable_action_id,
)
from hapa_language.storage import Storage
from hapa_language.wikidict_lineage import SnapshotLineageStore
from hapa_language.wikidict_slices import WikidictSliceProjector
from tests.test_wikidict_slices import import_and_qa, make_slice_fixture


def sha(value):
    return hashlib.sha256(value).hexdigest()


def sha_json(value):
    return sha(canonical_json(value).encode("utf-8"))


def write_canonical(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


def decision_opportunity():
    return {
        "schema_version": "hapa.language.expression-opportunity.v1",
        "opportunity_id": "opportunity:en-it:full-data-restore",
        "source_language": "en",
        "target_language": "it",
        "source_lexical_sense_id": "sense:en:full-data-restore:v1",
        "target_realization": "free_paraphrase",
        "snapshot_ids": ["snapshot:wikidict:fixture:v1"],
        "signal_ids": ["signal:fixture:full-data-restore"],
        "lexical_evidence_ids": ["evidence:lexical:full-data-restore"],
        "usage_evidence_ids": ["evidence:usage:full-data-restore"],
        "counterevidence_ids": [],
        "evidence_obligations": [],
        "method": "fixture_method",
        "method_version": "fixture-method-v1",
        "truth_status": "lexical_gap_hypothesis",
        "review_status": "bilingual_review_required",
        "evidence_sha256": sha(b"full-data-evidence"),
        "lineage_sha256": sha(b"full-data-lineage"),
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_status": "not_published",
        "extensions": {"x-fixture": True},
    }


def decision_action(sequence, action):
    opportunity_id = decision_opportunity()["opportunity_id"]
    key = "full-data-triage:%d" % sequence
    evidence = (
        ["evidence:lexical:full-data-restore", "evidence:usage:full-data-restore"]
        if action == "mark_card_candidate"
        else []
    )
    return {
        "schema_version": ACTION_SCHEMA,
        "action_id": stable_action_id(opportunity_id, key),
        "opportunity_id": opportunity_id,
        "sequence": sequence,
        "expected_version": sequence - 1,
        "idempotency_key": key,
        "occurred_at": "2026-07-16T%02d:00:00.000Z" % sequence,
        "actor_id": "curator:full-data-fixture",
        "action": action,
        "reason_code": "reason:full-data:%s" % action,
        "evidence_ids": evidence,
        "privacy_class": "local_private",
        "export_class": "never",
        "publication_side_effect": False,
        "accepted_for_teaching": False,
        "extensions": {"x-note": "private restore fixture"},
    }


class FullDataFixture:
    def __init__(self, root):
        self.root = Path(root)
        self.state = self.root / "state"
        self.state.mkdir()
        self.catalog_root = self.root / "catalogs"
        self.catalog_root.mkdir()
        self.wikidict_catalog = self.catalog_root / "wikidict.json"
        self.evidence_catalog = self.catalog_root / "evidence.json"
        write_canonical(self.wikidict_catalog, {"schema": "fixture.wikidict-catalog.v1"})
        write_canonical(self.evidence_catalog, {"schema": "fixture.evidence-catalog.v1"})

        self.content = "LICENSE + README + hello\tciao\n".encode("utf-8")
        self.content_sha256 = sha(self.content)
        self.git_blob_oid = "a" * 40
        inventory = [
            {
                "source_path": "wikidict-fixture/LICENSE",
                "role": "license",
                "git_blob_oid": self.git_blob_oid,
                "sha256": self.content_sha256,
                "bytes": len(self.content),
            },
            {
                "source_path": "wikidict-fixture/README.md",
                "role": "readme",
                "git_blob_oid": self.git_blob_oid,
                "sha256": self.content_sha256,
                "bytes": len(self.content),
            },
            {
                "source_path": "wikidict-fixture/data/en-it_wiki.txt",
                "role": "data",
                "artifact_id": "artifact:fixture:en-it",
                "git_blob_oid": self.git_blob_oid,
                "sha256": self.content_sha256,
                "bytes": len(self.content),
            },
        ]
        snapshot = {
            "schema_version": "hapa.language.wikidict-object-snapshot.v1",
            "source_id": "fixture:wikidict-core",
            "source_manifest_digest": sha(b"fixture-source-catalog"),
            "scope": "bounded_full_data_backup_fixture",
            "repositories": [],
            "languages": ["en", "it"],
            "logical_artifact_count": 3,
            "unique_blob_count": 1,
            "inventory": inventory,
            "content_groups": [
                {
                    "sha256": self.content_sha256,
                    "source_paths": [row["source_path"] for row in inventory],
                }
            ],
            "truth_boundary": "fixture_alignment_not_lexical_equivalence",
        }
        snapshot["manifest_digest"] = sha_json(snapshot)
        snapshot["snapshot_id"] = "wikidict-snapshot-" + snapshot["manifest_digest"]
        self.snapshot = snapshot

        artifacts = ArtifactStore(self.state)
        self.artifact = artifacts.put_bytes(
            self.content,
            source={
                "identifier": snapshot["source_id"],
                "source_paths": [row["source_path"] for row in inventory],
                "git_blob_oid": self.git_blob_oid,
            },
            license={"identifier": "CC0-1.0", "redistributable": True},
            consent={"required": False, "granted": False},
            retention={"policy": "immutable_dataset_snapshot"},
            privacy_class="local_private",
            export_class="private_backup",
            extensions={
                "dataset_snapshot": {
                    "snapshot_id": snapshot["snapshot_id"],
                    "manifest_digest": snapshot["manifest_digest"],
                    "source_manifest_digest": snapshot["source_manifest_digest"],
                    "closure_status": "candidate_closure",
                }
            },
        )
        self.unrelated_canary = b"UNRELATED_PRIVATE_NEVER_BACKUP_CANARY"
        self.unrelated = artifacts.put_bytes(
            self.unrelated_canary,
            source={"identifier": "fixture:unrelated-private-media"},
            license={"identifier": "fixture-private", "redistributable": False},
            consent={"required": True, "granted": True},
            retention={"policy": "local_until_deleted"},
            privacy_class="local_private",
            export_class="never",
        )
        artifacts.close()

        acquisition = self.state / "acquisition"
        for name in ("jobs", "quarantine", "staging", "sources"):
            (acquisition / name).mkdir(parents=True)
        job = {
            "schema_version": "hapa.language.wikidict-acquisition.v1",
            "job_id": "fixture-full-data-job",
            "source_id": snapshot["source_id"],
            "status": "verified",
            "snapshot": snapshot,
        }
        job["receipt_digest"] = sha_json(job)
        self.job_path = acquisition / "jobs" / "fixture-full-data-job.json"
        write_canonical(self.job_path, job)

        self.corpus = CorpusStore(self.state)
        dataset = self.corpus.register_dataset(
            {
                "snapshot_id": snapshot["snapshot_id"],
                "catalog_id": "fixture:catalog",
                "source_kind": "wikidict_fixture",
                "source_revision": snapshot["source_manifest_digest"],
                "artifact_manifest_sha256": snapshot["manifest_digest"],
                "license_identifier": "CC0-1.0",
            }
        )
        self.dataset = dataset
        self.corpus.register_file(
            {
                "dataset_id": dataset["dataset_id"],
                "artifact_sha256": self.content_sha256,
                "source_path": "wikidict-fixture/data/en-it_wiki.txt",
                "artifact_kind": "directed_title_alignment",
                "source_language": "en",
                "target_language": "it",
                "source_revision": snapshot["source_manifest_digest"],
                "byte_length": len(self.content),
                "row_count": 1,
                "license_identifier": "CC0-1.0",
            }
        )
        self.corpus.record_import_run(
            {
                "dataset_id": dataset["dataset_id"],
                "status": "verified",
                "imported_rows": 1,
                "rejected_rows": 0,
                "receipt": {
                    "schema_version": "fixture.import-receipt.v1",
                    "snapshot_id": snapshot["snapshot_id"],
                },
            }
        )
        self.corpus.put_title("en", "hello")
        self.corpus.put_title("it", "ciao")
        self.corpus.replace_coverage(
            {
                "dataset_id": dataset["dataset_id"],
                "source_language": "en",
                "target_language": "it",
                "method_version": "fixture-coverage-v1",
                "eligible_rows": 1,
                "quarantined_rows": 0,
                "source_titles": 1,
                "target_titles": 1,
                "coverage_basis_points": 10000,
                "pairs": {"aligned": 1},
            }
        )
        for kind in ("slice", "current", "diff", "query"):
            write_canonical(
                self.state / "receipts" / kind / (kind + ".json"),
                {
                    "schema_version": "fixture.%s-receipt.v1" % kind,
                    "artifact_sha256": self.content_sha256,
                    "snapshot_id": snapshot["snapshot_id"],
                },
            )
        (self.state / "bootstrap-token.txt").write_text(
            "BOOTSTRAP_SECRET_MUST_NOT_LEAVE_STATE", encoding="utf-8"
        )
        self.manager = FullDataBackupManager(
            self.state,
            catalog_paths={
                "wikidict": self.wikidict_catalog,
                "evidence": self.evidence_catalog,
            },
            reserve_bytes=0,
            max_logical_bytes=32 * 1024 * 1024,
            capacity_control_root=self.root / "capacity-control",
        )

    def populate_data_foundation(self):
        self.corpus.put_opportunity(decision_opportunity())
        registry = OpportunityDecisionRegistry(
            self.manager.legacy_manager.storage, self.corpus
        )
        registry.record(decision_action(1, "needs_evidence"))
        registry.record(decision_action(2, "mark_card_candidate"))

        foundation = self.state / "data-foundation"
        jobs = foundation / "jobs"
        jobs.mkdir(parents=True)
        result = {
            "opportunity_id": decision_opportunity()["opportunity_id"],
            "decision_version": 2,
            "candidate_only": True,
            "accepted_for_teaching": False,
        }
        basis = {
            "schema_version": "hapa.language.data-foundation-job.v1",
            "job_id": "data-foundation-job:sha256:" + sha(b"full-data-job"),
            "operation": "triage",
            "status": "completed",
            "created_at": "2026-07-16T03:00:00.000Z",
            "command_sha256": sha(b"full-data-command"),
            "result_sha256": sha_json(result),
            "result": result,
            "privacy_class": "local_private",
            "export_class": "never",
        }
        job = {**basis, "job_sha256": sha_json(basis)}
        job_path = jobs / ("triage-" + sha(b"full-data-job-key") + ".json")
        write_canonical(job_path, job)
        job_path.chmod(0o600)

        index = OpportunityEvidenceIndex(
            foundation / "opportunity-evidence.sqlite",
            mode="synthetic_fixture",
        )
        binding = make_fixture_source_binding(
            "fixture:full-data-index",
            "lexical_sense",
            "fixture:full-data-index-independent",
        )
        sense = make_lexical_sense_record(
            mode="synthetic_fixture",
            source_native_id="fixture:full-data-sense",
            sense_version="fixture:v1",
            language="en",
            lemma_text="restore",
            part_of_speech="verb",
            definition_text="synthetic restore fixture only",
            scope_id="scope:full-data-restore",
            source_binding=binding,
            entity_profile=make_entity_profile(
                "fixture:full-data-entity", "lexical_entry"
            ),
        )
        target_sense = make_lexical_sense_record(
            mode="synthetic_fixture",
            source_native_id="fixture:full-data-sense-it",
            sense_version="fixture:v1",
            language="it",
            lemma_text="ripristinare",
            part_of_speech="verb",
            definition_text="synthetic Italian restore fixture only",
            scope_id="scope:full-data-restore",
            source_binding=make_fixture_source_binding(
                "fixture:full-data-index-it",
                "lexical_sense",
                "fixture:full-data-index-it-independent",
            ),
            entity_profile=make_entity_profile(
                "fixture:full-data-entity-it", "lexical_entry"
            ),
        )
        usage = make_usage_evidence_record(
            mode="synthetic_fixture",
            source_native_id="fixture:full-data-usage",
            language="en",
            sense_id=sense["sense_id"],
            expression_text="restore",
            context_text="restore locally",
            match_start=0,
            match_end=7,
            usage_branch="exact_lexeme",
            source_binding=make_fixture_source_binding(
                "fixture:full-data-usage-source",
                "monolingual_usage",
                "fixture:full-data-usage-independent",
            ),
            entity_profile=make_entity_profile(
                "fixture:full-data-usage-entity", "usage_context"
            ),
        )
        alignment = make_alignment_edge_record(
            mode="synthetic_fixture",
            source_sense_id=sense["sense_id"],
            target_sense_id=target_sense["sense_id"],
            source_language="en",
            target_language="it",
            relationship="exact",
            scope_id="scope:full-data-restore",
            support_kind="target_realization",
            source_binding=make_fixture_source_binding(
                "fixture:full-data-alignment-source",
                "annotation",
                "fixture:full-data-alignment-independent",
            ),
            entity_profile=make_entity_profile(
                "fixture:full-data-alignment-entity", "lexical_mapping"
            ),
        )
        index.ingest_lexical_senses([sense, target_sense])
        index.ingest_usage_evidence([usage])
        index.ingest_alignment_edges([alignment])
        return {
            "registry": registry,
            "job": job,
            "sense": sense,
            "usage": usage,
            "alignment": alignment,
        }

    def create(self, name, operation=None, **kwargs):
        return self.manager.create(
            self.root / name,
            operation_id=operation or (name + "-operation"),
            copy_strategy=kwargs.pop("copy_strategy", "byte_copy"),
            **kwargs,
        )


class FullDataBackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.fixture = FullDataFixture(self.temporary.name)

    def tearDown(self):
        self.fixture.corpus.close()
        self.temporary.cleanup()

    def _assert_low_peak_query_provider_backup_roundtrip(
        self, storage_profile, receipt_schema
    ):
        root = Path(self.temporary.name)
        query_fixture = root / ("query-fixture-" + storage_profile)
        query_fixture.mkdir()
        registry, contract = make_slice_fixture(query_fixture)
        query_state = root / ("query-state-" + storage_profile)
        corpus, imported, qa, acquisition = import_and_qa(
            query_fixture,
            query_state,
            registry,
            contract,
            "2026-07-16T01:00:00.000Z",
        )
        seal = WikidictSliceProjector(corpus, registry).seal(
            imported["import_run_id"], qa["qa_run_id"], acquisition
        )
        receipt = LegacyQueryIndexBuilder(
            query_state,
            corpus,
            seal,
            storage_profile=storage_profile,
            build_strategy=QUERY_BUILD_STRATEGY_LOW_PEAK,
        ).build()
        source_provider = legacy_query_index_directory(query_state, receipt)
        relative = source_provider.relative_to(
            Path(os.path.realpath(str(query_state)))
        )
        managed_provider = self.fixture.state / relative
        managed_provider.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_provider, managed_provider)
        corpus.close()

        registration = SnapshotLineageStore(
            self.fixture.state
        ).register_legacy(managed_provider)
        self.assertEqual(
            registration["provider_locator"],
            {"kind": "state_relative", "path": relative.as_posix()},
        )
        created = self.fixture.create("low-peak-" + storage_profile)
        verified = self.fixture.manager.verify(created["path"])
        self.assertTrue(verified["ok"], verified["errors"])
        audit = verified["legacy_query_audit"]
        self.assertEqual(audit["registered_snapshot_count"], 1)
        self.assertEqual(audit["snapshots"][0]["storage_profile"], storage_profile)
        self.assertIn("low-peak/v1/strategies/sha256", audit["snapshots"][0]["provider_path"])

        self.fixture.corpus.close()
        shutil.rmtree(self.fixture.state)
        restored = self.fixture.manager.restore(
            created["path"], self.fixture.state, offline=True
        )
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["legacy_query_audit"], audit)
        restored_provider = self.fixture.state / relative
        provider = LegacySnapshotIndex(restored_provider)
        core = CorpusQueryCore(provider)
        try:
            self.assertEqual(provider.receipt["schema"], receipt_schema)
            self.assertTrue(core.health(receipt["snapshot_id"])["ok"])
            self.assertTrue(core.query_plan_audit()["ok"])
        finally:
            core.close()

    def test_low_peak_v1_query_provider_survives_full_backup_restore(self):
        self._assert_low_peak_query_provider_backup_roundtrip(
            QUERY_STORAGE_PROFILE_V1, QUERY_RECEIPT_SCHEMA_V3
        )

    def test_low_peak_v2_query_provider_survives_full_backup_restore(self):
        self._assert_low_peak_query_provider_backup_roundtrip(
            QUERY_STORAGE_PROFILE_V2, QUERY_RECEIPT_SCHEMA_V4
        )

    def _write_restore_marker(
        self,
        created,
        target,
        *,
        state,
        displaced_identity,
        installed_identity=None,
    ):
        from hapa_language import full_data_backup as backup_module

        target = Path(target).absolute()
        verification = self.fixture.manager.verify(created["path"])
        restore_identity = hashlib.sha256(str(target).encode("utf-8")).hexdigest()
        displaced = target.parent / (
            ".full-data-restore-displaced-" + restore_identity
        )
        marker = target.parent / (
            ".full-data-restore-debt-" + restore_identity + ".json"
        )
        rollback = target.parent / (
            ".full-data-restore-uncommitted-install-" + restore_identity
        )
        basis = {
            "schema": backup_module.RESTORE_DEBT_SCHEMA,
            "state": state,
            "target_sha256": restore_identity,
            "backup_id": verification["manifest"]["backup_id"],
            "manifest_digest": verification["manifest_digest"],
            "displaced_name": displaced.name,
            "displaced_identity": list(displaced_identity),
            "installed_identity": (
                None
                if installed_identity is None
                else list(installed_identity)
            ),
            "recovery_code": None,
            "target_semantics": "transition_pending",
            "manual_operator_action_required": False,
            "automatic_cleanup": False,
            "retry_permitted": True,
            "retry_mode": "normal",
            "retained_trees": [],
        }
        value = {**basis, "marker_sha256": sha_json(basis)}
        backup_module._write_json_control(marker, value)
        return displaced, marker, rollback

    def _write_restore_marker_value(
        self,
        created,
        target,
        *,
        schema,
        state,
        displaced_identity,
        installed_identity=None,
        valid_marker_digest=True,
    ):
        from hapa_language import full_data_backup as backup_module

        target = Path(target).absolute()
        verification = self.fixture.manager.verify(created["path"])
        restore_identity = hashlib.sha256(
            str(target).encode("utf-8")
        ).hexdigest()
        displaced = target.parent / (
            ".full-data-restore-displaced-" + restore_identity
        )
        marker = target.parent / (
            ".full-data-restore-debt-" + restore_identity + ".json"
        )
        rollback = target.parent / (
            ".full-data-restore-uncommitted-install-" + restore_identity
        )
        basis = {
            "schema": schema,
            "state": state,
            "target_sha256": restore_identity,
            "backup_id": verification["manifest"]["backup_id"],
            "manifest_digest": verification["manifest_digest"],
            "displaced_name": displaced.name,
            "displaced_identity": (
                None
                if displaced_identity is None
                else list(displaced_identity)
            ),
            "installed_identity": (
                None
                if installed_identity is None
                else list(installed_identity)
            ),
        }
        if schema != backup_module.RESTORE_DEBT_SCHEMA_V1:
            basis.update(
                {
                    "recovery_code": None,
                    "target_semantics": "transition_pending",
                    "manual_operator_action_required": False,
                    "automatic_cleanup": False,
                    "retry_permitted": True,
                    "retained_trees": [],
                }
            )
        if schema == backup_module.RESTORE_DEBT_SCHEMA_V3:
            basis["retry_mode"] = "normal"
        value = {
            **basis,
            "marker_sha256": (
                sha_json(basis) if valid_marker_digest else "0" * 64
            ),
        }
        backup_module._write_json_control(marker, value)
        return displaced, marker, rollback

    def _prepare_installed_recovery_halfway(self, prefix):
        created = self.fixture.create(prefix + "-source")
        parent = Path(self.temporary.name)
        target = parent / (prefix + "-target")
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes((prefix + " old target").encode("utf-8"))
        old_details = target.lstat()
        old_identity = (int(old_details.st_dev), int(old_details.st_ino))

        installed_source = parent / (prefix + "-installed")
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_details = installed_source.lstat()
        installed_identity = (
            int(installed_details.st_dev),
            int(installed_details.st_ino),
        )
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(installed_source), str(rollback))
        return {
            "created": created,
            "target": target,
            "original": original,
            "old_identity": old_identity,
            "installed_identity": installed_identity,
            "displaced": displaced,
            "marker": marker,
            "rollback": rollback,
        }

    def _native_move_race_adapter(
        self,
        parent,
        matcher,
        *,
        injected_failure=None,
    ):
        from hapa_language import full_data_backup as backup_module

        real_adapter = backup_module._darwin_renameatx_noreplace
        captured = []

        def adapter(from_fd, from_name, to_fd, to_name):
            source_name = os.fsdecode(from_name)
            destination_name = os.fsdecode(to_name)
            if (
                injected_failure is not None
                and injected_failure(source_name, destination_name)
            ):
                raise OSError(backup_module.errno.EIO, "fixture move failure")
            if matcher(source_name, destination_name):
                self.assertEqual(captured, [])
                source_path = Path(parent) / source_name
                destination_path = Path(parent) / destination_name
                source_fd = os.open(
                    from_name,
                    os.O_RDONLY
                    | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=from_fd,
                )
                destination_fd = -1
                try:
                    source_details = os.fstat(source_fd)
                    source_identity = (
                        int(source_details.st_dev),
                        int(source_details.st_ino),
                    )
                    source_sentinel = source_path / ".race-source-sentinel"
                    source_sentinel.write_bytes(b"operation-owned source")
                    os.mkdir(to_name, 0o700, dir_fd=to_fd)
                    destination_fd = os.open(
                        to_name,
                        os.O_RDONLY
                        | getattr(os, "O_DIRECTORY", 0)
                        | getattr(os, "O_NOFOLLOW", 0),
                        dir_fd=to_fd,
                    )
                    destination_details = os.fstat(destination_fd)
                    destination_identity = (
                        int(destination_details.st_dev),
                        int(destination_details.st_ino),
                    )
                    self.assertEqual(os.listdir(destination_fd), [])
                    captured.append(
                        {
                            "source": source_path,
                            "source_identity": source_identity,
                            "destination": destination_path,
                            "destination_identity": destination_identity,
                        }
                    )
                    try:
                        real_adapter(
                            from_fd, from_name, to_fd, to_name
                        )
                    except OSError as conflict:
                        self.assertIn(
                            conflict.errno,
                            {
                                backup_module.errno.EEXIST,
                                backup_module.errno.ENOTEMPTY,
                            },
                        )
                        observed = os.stat(
                            to_name,
                            dir_fd=to_fd,
                            follow_symlinks=False,
                        )
                        self.assertEqual(
                            (int(observed.st_dev), int(observed.st_ino)),
                            destination_identity,
                        )
                        sentinel_fd = os.open(
                            ".race-destination-sentinel",
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                            0o600,
                            dir_fd=destination_fd,
                        )
                        try:
                            os.write(sentinel_fd, b"concurrent destination")
                            os.fsync(sentinel_fd)
                        finally:
                            os.close(sentinel_fd)
                        raise
                    self.fail("native no-replace move replaced an occupied name")
                finally:
                    if destination_fd >= 0:
                        os.close(destination_fd)
                    os.close(source_fd)
            return real_adapter(from_fd, from_name, to_fd, to_name)

        return adapter, captured

    def _assert_native_move_race_survived(self, captured):
        from hapa_language import full_data_backup as backup_module

        self.assertEqual(len(captured), 1)
        race = captured[0]
        self.assertEqual(
            backup_module._path_identity(
                race["source"], kind="directory"
            ),
            race["source_identity"],
        )
        self.assertEqual(
            (race["source"] / ".race-source-sentinel").read_bytes(),
            b"operation-owned source",
        )
        self.assertEqual(
            backup_module._path_identity(
                race["destination"], kind="directory"
            ),
            race["destination_identity"],
        )
        self.assertEqual(
            (
                race["destination"] / ".race-destination-sentinel"
            ).read_bytes(),
            b"concurrent destination",
        )

    def _seed_installed_recovery(self, created, target):
        from hapa_language import full_data_backup as backup_module

        old_identity = backup_module._path_identity(target, kind="directory")
        installed_source = target.with_name(target.name + "-installed-fixture")
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_identity = backup_module._path_identity(
            installed_source, kind="directory"
        )
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(target), str(displaced))
        os.replace(str(installed_source), str(target))
        return {
            "displaced": displaced,
            "marker": marker,
            "rollback": rollback,
            "old_identity": old_identity,
            "installed_identity": installed_identity,
        }

    def test_capacity_translation_preserves_nested_cleanup_evidence(self):
        source = CapacityReservationError(
            "capacity_ledger_rollback_failed", "fixture capacity failure"
        )
        source.original_error_code = "OSError"
        source.cleanup_evidence = {
            "status": "pending_repair",
            "cleanup_error": "fixture_cleanup",
        }

        class Lease:
            def check(self, *, force=False):
                raise source

        with self.assertRaises(FullDataBackupError) as translated:
            FullDataBackupManager._capacity_progress(Lease(), force=True)
        self.assertEqual(
            translated.exception.code, "capacity_ledger_rollback_failed"
        )
        self.assertEqual(translated.exception.original_error_code, "OSError")
        self.assertEqual(
            translated.exception.cleanup_evidence,
            source.cleanup_evidence,
        )

    def test_control_append_preserves_concurrent_name_replacement(self):
        from hapa_language import full_data_backup as backup_module

        root = Path(self.temporary.name)
        marker = root / "restore-control.json"
        original_value = {"state": "prepared", "generation": 1}
        marker_identity = backup_module._write_json_control(
            marker, original_value
        )
        survivor = root / "attempt-owned-control-survivor.json"
        replacement_bytes = b"unrelated concurrent replacement\n"
        real_write = os.write
        replaced = {"value": False}

        def replace_name_then_append(descriptor, value):
            if not replaced["value"]:
                replaced["value"] = True
                os.replace(str(marker), str(survivor))
                marker.write_bytes(replacement_bytes)
                os.chmod(marker, 0o600)
            return real_write(descriptor, value)

        with mock.patch(
            "hapa_language.full_data_backup.os.write",
            side_effect=replace_name_then_append,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                backup_module._write_json_control(
                    marker,
                    {"state": "installed", "generation": 2},
                    replace_identity=marker_identity,
                )

        self.assertEqual(
            blocked.exception.code, "operation_marker_identity_drift"
        )
        self.assertEqual(marker.read_bytes(), replacement_bytes)
        recovered, recovered_identity = backup_module._read_json_control(
            survivor
        )
        self.assertEqual(recovered, {"state": "installed", "generation": 2})
        self.assertEqual(recovered_identity, marker_identity)

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_atomic_restore_move_never_replaces_occupied_empty_directory(self):
        from hapa_language import full_data_backup as backup_module

        root = Path(self.temporary.name) / "atomic-no-replace"
        root.mkdir()
        source = root / "source"
        destination = root / "destination"
        source.mkdir()
        (source / "owned").write_bytes(b"operation-owned source")
        source_details = source.lstat()
        source_identity = (
            int(source_details.st_dev),
            int(source_details.st_ino),
        )
        real_adapter = backup_module._darwin_renameatx_noreplace
        raced_identity = {"value": None}

        def create_destination_then_rename(
            from_fd, from_name, to_fd, to_name
        ):
            os.mkdir(to_name, dir_fd=to_fd)
            details = os.stat(to_name, dir_fd=to_fd, follow_symlinks=False)
            raced_identity["value"] = (
                int(details.st_dev),
                int(details.st_ino),
            )
            return real_adapter(from_fd, from_name, to_fd, to_name)

        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=create_destination_then_rename,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                backup_module._rename_directory_noreplace(
                    source,
                    destination,
                    expected_identity=source_identity,
                    conflict_code="fixture_destination_conflict",
                    failure_code="fixture_move_failed",
                )
        self.assertEqual(blocked.exception.code, "fixture_destination_conflict")
        self.assertEqual(
            (source / "owned").read_bytes(), b"operation-owned source"
        )
        self.assertEqual(
            backup_module._path_identity(source, kind="directory"),
            source_identity,
        )
        self.assertEqual(
            backup_module._path_identity(destination, kind="directory"),
            raced_identity["value"],
        )

        destination.rmdir()
        backup_module._rename_directory_noreplace(
            source,
            destination,
            expected_identity=source_identity,
            conflict_code="fixture_destination_conflict",
            failure_code="fixture_move_failed",
        )
        self.assertFalse(source.exists())
        self.assertEqual(
            backup_module._path_identity(destination, kind="directory"),
            source_identity,
        )
        self.assertEqual(
            (destination / "owned").read_bytes(), b"operation-owned source"
        )

    def test_atomic_restore_move_fails_closed_when_primitive_is_unavailable(self):
        from hapa_language import full_data_backup as backup_module

        root = Path(self.temporary.name) / "atomic-no-replace-unavailable"
        root.mkdir()
        source = root / "source"
        destination = root / "destination"
        source.mkdir()
        source_identity = backup_module._path_identity(
            source, kind="directory"
        )
        with mock.patch.object(backup_module.sys, "platform", "unsupported"):
            with mock.patch(
                "hapa_language.full_data_backup.os.rename"
            ) as rename_fallback, mock.patch(
                "hapa_language.full_data_backup.os.replace"
            ) as replace_fallback:
                with self.assertRaises(FullDataBackupError) as blocked:
                    backup_module._rename_directory_noreplace(
                        source,
                        destination,
                        expected_identity=source_identity,
                        conflict_code="fixture_destination_conflict",
                        failure_code="fixture_move_failed",
                    )
        self.assertEqual(
            blocked.exception.code, "restore_atomic_noreplace_unavailable"
        )
        rename_fallback.assert_not_called()
        replace_fallback.assert_not_called()
        self.assertEqual(
            backup_module._path_identity(source, kind="directory"),
            source_identity,
        )
        self.assertFalse(destination.exists())

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_atomic_restore_move_fails_closed_when_filesystem_rejects_flag(self):
        from hapa_language import full_data_backup as backup_module

        root = Path(self.temporary.name) / "atomic-no-replace-unsupported"
        root.mkdir()
        source = root / "source"
        destination = root / "destination"
        source.mkdir()
        source_identity = backup_module._path_identity(
            source, kind="directory"
        )
        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=OSError(backup_module.errno.ENOTSUP, "unsupported"),
        ), mock.patch(
            "hapa_language.full_data_backup.os.rename"
        ) as rename_fallback, mock.patch(
            "hapa_language.full_data_backup.os.replace"
        ) as replace_fallback:
            with self.assertRaises(FullDataBackupError) as blocked:
                backup_module._rename_directory_noreplace(
                    source,
                    destination,
                    expected_identity=source_identity,
                    conflict_code="fixture_destination_conflict",
                    failure_code="fixture_move_failed",
                )
        self.assertEqual(
            blocked.exception.code,
            "restore_atomic_noreplace_unsupported_filesystem",
        )
        rename_fallback.assert_not_called()
        replace_fallback.assert_not_called()
        self.assertEqual(
            backup_module._path_identity(source, kind="directory"),
            source_identity,
        )
        self.assertFalse(destination.exists())

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_displacement_route_preserves_racing_empty_destination(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-displacement-race-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-displacement-race-target"
        target.mkdir()
        (target / "old").write_bytes(b"original target remains")
        target_identity = backup_module._path_identity(
            target, kind="directory"
        )
        real_adapter = backup_module._darwin_renameatx_noreplace
        raced = {"path": None, "identity": None}

        def race_displaced_name(from_fd, from_name, to_fd, to_name):
            destination_name = os.fsdecode(to_name)
            if destination_name.startswith(".full-data-restore-displaced-"):
                os.mkdir(to_name, dir_fd=to_fd)
                details = os.stat(
                    to_name, dir_fd=to_fd, follow_symlinks=False
                )
                raced["path"] = parent / destination_name
                raced["identity"] = (
                    int(details.st_dev),
                    int(details.st_ino),
                )
            return real_adapter(from_fd, from_name, to_fd, to_name)

        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=race_displaced_name,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(blocked.exception.code, "restore_displaced_conflict")
        self.assertEqual(
            backup_module._path_identity(target, kind="directory"),
            target_identity,
        )
        self.assertEqual(
            (target / "old").read_bytes(), b"original target remains"
        )
        self.assertEqual(
            backup_module._path_identity(raced["path"], kind="directory"),
            raced["identity"],
        )
        self.assertEqual(list(raced["path"].iterdir()), [])
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["automatic_cleanup"])
        self.assertFalse(evidence["retry_permitted"])
        self.assertEqual(
            evidence["target_semantics"], "target_not_modified_by_restore"
        )

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_recovery_routes_preserve_racing_empty_destinations(self):
        restore_source = inspect.getsource(FullDataBackupManager.restore)
        self.assertEqual(
            restore_source.count("_rename_directory_noreplace("), 10
        )
        created = self.fixture.create("restore-recovery-race-source")
        parent = Path(self.temporary.name)

        for state, expected_code in (
            ("prepared", "restore_prepared_target_conflict"),
            ("displaced", "restore_recovered_target_conflict"),
        ):
            with self.subTest(state=state):
                target = parent / ("restore-%s-race-target" % state)
                target.mkdir()
                (target / "old").write_bytes(
                    ("old-%s" % state).encode("ascii")
                )
                details = target.lstat()
                displaced, _marker, _rollback = self._write_restore_marker(
                    created,
                    target,
                    state=state,
                    displaced_identity=(
                        int(details.st_dev),
                        int(details.st_ino),
                    ),
                )
                os.replace(str(target), str(displaced))
                adapter, captured = self._native_move_race_adapter(
                    parent,
                    lambda source, destination, displaced=displaced, target=target: (
                        source == displaced.name and destination == target.name
                    ),
                )
                with mock.patch(
                    "hapa_language.full_data_backup._darwin_renameatx_noreplace",
                    side_effect=adapter,
                ):
                    with self.assertRaises(FullDataBackupError) as blocked:
                        self.fixture.manager.restore(
                            created["path"], target, offline=True, replace=True
                        )
                self.assertEqual(blocked.exception.code, expected_code)
                self._assert_native_move_race_survived(captured)
                self.assertFalse(
                    blocked.exception.cleanup_evidence["automatic_cleanup"]
                )
                self.assertFalse(
                    blocked.exception.cleanup_evidence["retry_permitted"]
                )

        for route in ("quarantine", "return-old-target"):
            with self.subTest(route=route):
                target = parent / ("restore-installed-%s-target" % route)
                target.mkdir()
                (target / "old").write_bytes(
                    ("old-%s" % route).encode("ascii")
                )
                seeded = self._seed_installed_recovery(created, target)
                if route == "quarantine":
                    matcher = lambda source, destination, rollback=seeded[
                        "rollback"
                    ]: destination == rollback.name
                    expected_code = "restore_uncommitted_install_conflict"
                else:
                    matcher = lambda source, destination, displaced=seeded[
                        "displaced"
                    ], target=target: (
                        source == displaced.name and destination == target.name
                    )
                    expected_code = "restore_recovered_target_conflict"
                adapter, captured = self._native_move_race_adapter(
                    parent, matcher
                )
                with mock.patch(
                    "hapa_language.full_data_backup._darwin_renameatx_noreplace",
                    side_effect=adapter,
                ):
                    with self.assertRaises(FullDataBackupError) as blocked:
                        self.fixture.manager.restore(
                            created["path"], target, offline=True, replace=True
                        )
                self.assertEqual(blocked.exception.code, expected_code)
                self._assert_native_move_race_survived(captured)
                evidence = blocked.exception.cleanup_evidence
                self.assertFalse(evidence["automatic_cleanup"])
                self.assertFalse(evidence["retry_permitted"])
                self.assertGreaterEqual(len(evidence["retained_trees"]), 2)

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_install_and_inner_rollback_routes_preserve_races(self):
        created = self.fixture.create("restore-install-route-race-source")
        parent = Path(self.temporary.name)

        target = parent / "restore-stage-install-race-target"
        adapter, captured = self._native_move_race_adapter(
            parent,
            lambda source, destination: (
                source.startswith(".full-data-restore-stage-")
                and destination == target.name
            ),
        )
        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=adapter,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True
                )
        self.assertEqual(blocked.exception.code, "restore_install_conflict")
        self._assert_native_move_race_survived(captured)
        self.assertFalse(blocked.exception.cleanup_evidence["automatic_cleanup"])

        rollback_target = parent / "restore-inner-rollback-race-target"
        rollback_target.mkdir()
        (rollback_target / "old").write_bytes(b"old target")
        restore_identity = hashlib.sha256(
            str(rollback_target.absolute()).encode("utf-8")
        ).hexdigest()
        displaced_name = ".full-data-restore-displaced-" + restore_identity
        adapter, captured = self._native_move_race_adapter(
            parent,
            lambda source, destination: (
                source == displaced_name
                and destination == rollback_target.name
            ),
            injected_failure=lambda source, destination: (
                source.startswith(".full-data-restore-stage-")
                and destination == rollback_target.name
            ),
        )
        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=adapter,
        ):
            with self.assertRaises(FullDataBackupError) as rolled_back:
                self.fixture.manager.restore(
                    created["path"],
                    rollback_target,
                    offline=True,
                    replace=True,
                )
        self.assertEqual(
            rolled_back.exception.code, "restore_install_rollback_failed"
        )
        self.assertEqual(
            rolled_back.exception.original_error_code, "restore_install_failed"
        )
        self.assertEqual(
            rolled_back.exception.cleanup_error_code,
            "restore_install_rollback_conflict",
        )
        self._assert_native_move_race_survived(captured)
        self.assertFalse(
            rolled_back.exception.cleanup_evidence["automatic_cleanup"]
        )

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_finalizer_routes_preserve_racing_empty_destinations(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-finalizer-route-race-source")
        parent = Path(self.temporary.name)
        real_audit = backup_module._corpus_audit

        for route in ("quarantine", "return-old-target"):
            with self.subTest(route=route):
                target = parent / ("restore-finalizer-%s-target" % route)
                target.mkdir()
                (target / "old").write_bytes(
                    ("old-%s" % route).encode("ascii")
                )

                def fail_final_audit(path, target=target):
                    if Path(path) == target / "corpus" / "corpus.sqlite3":
                        raise FullDataBackupError(
                            "fixture_final_audit_failure",
                            "fixture final audit failure",
                        )
                    return real_audit(path)

                if route == "quarantine":
                    matcher = lambda source, destination: destination.startswith(
                        ".full-data-restore-failed-install-"
                    )
                    expected_cleanup = "restore_rollback_conflict"
                else:
                    restore_identity = hashlib.sha256(
                        str(target.absolute()).encode("utf-8")
                    ).hexdigest()
                    displaced_name = (
                        ".full-data-restore-displaced-" + restore_identity
                    )
                    matcher = lambda source, destination, displaced_name=displaced_name, target=target: (
                        source == displaced_name
                        and destination == target.name
                    )
                    expected_cleanup = "restore_recovered_target_conflict"
                adapter, captured = self._native_move_race_adapter(
                    parent, matcher
                )
                with mock.patch(
                    "hapa_language.full_data_backup._darwin_renameatx_noreplace",
                    side_effect=adapter,
                ), mock.patch(
                    "hapa_language.full_data_backup._corpus_audit",
                    side_effect=fail_final_audit,
                ):
                    with self.assertRaises(FullDataBackupError) as blocked:
                        self.fixture.manager.restore(
                            created["path"],
                            target,
                            offline=True,
                            replace=True,
                        )
                self.assertEqual(
                    blocked.exception.code, "restore_failure_cleanup_failed"
                )
                self.assertEqual(
                    blocked.exception.original_error_code,
                    "fixture_final_audit_failure",
                )
                self.assertEqual(
                    blocked.exception.cleanup_error_code, expected_cleanup
                )
                self._assert_native_move_race_survived(captured)
                evidence = blocked.exception.cleanup_evidence
                self.assertFalse(evidence["automatic_cleanup"])
                self.assertFalse(evidence["retry_permitted"])
                self.assertGreaterEqual(len(evidence["retained_trees"]), 1)

        target = parent / "restore-fallback-return-race-target"
        target.mkdir()
        (target / "old").write_bytes(b"old fallback target")
        restore_identity = hashlib.sha256(
            str(target.absolute()).encode("utf-8")
        ).hexdigest()
        displaced_name = ".full-data-restore-displaced-" + restore_identity
        adapter, captured = self._native_move_race_adapter(
            parent,
            lambda source, destination: (
                source == displaced_name and destination == target.name
            ),
        )
        real_write = backup_module._write_json_control

        def fail_displaced_marker(path, value, *, replace_identity=None):
            if value.get("state") == "displaced":
                raise FullDataBackupError(
                    "fixture_displaced_marker_failure",
                    "fixture displaced marker failure",
                )
            return real_write(
                path, value, replace_identity=replace_identity
            )

        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=adapter,
        ), mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=fail_displaced_marker,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(
            blocked.exception.code, "restore_failure_cleanup_failed"
        )
        self.assertEqual(
            blocked.exception.original_error_code,
            "fixture_displaced_marker_failure",
        )
        self.assertEqual(
            blocked.exception.cleanup_error_code,
            "restore_recovered_target_conflict",
        )
        self._assert_native_move_race_survived(captured)
        self.assertFalse(blocked.exception.cleanup_evidence["automatic_cleanup"])

    def test_restore_marker_name_swap_returns_detached_truthful_evidence(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-marker-name-swap-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-marker-name-swap-target"
        target.mkdir()
        (target / "old").write_bytes(b"old target survives marker swap")
        restore_identity = hashlib.sha256(
            str(target.absolute()).encode("utf-8")
        ).hexdigest()
        marker = parent / (
            ".full-data-restore-debt-" + restore_identity + ".json"
        )
        survivor = parent / "attempt-owned-marker-survivor.json"
        replacement_bytes = b"unrelated concurrent marker replacement\n"
        real_write = backup_module._write_json_control
        swapped = {"value": False}

        def swap_before_displaced_append(
            path, value, *, replace_identity=None
        ):
            if value.get("state") == "displaced" and not swapped["value"]:
                swapped["value"] = True
                os.replace(str(marker), str(survivor))
                marker.write_bytes(replacement_bytes)
                marker.chmod(0o600)
            return real_write(
                path, value, replace_identity=replace_identity
            )

        with mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=swap_before_displaced_append,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertEqual(
            blocked.exception.code, "restore_failure_cleanup_failed"
        )
        self.assertEqual(
            blocked.exception.original_error_code,
            "operation_marker_identity_drift",
        )
        self.assertEqual(
            blocked.exception.cleanup_error_code,
            "operation_marker_identity_drift",
        )
        self.assertEqual(marker.read_bytes(), replacement_bytes)
        self.assertEqual(
            (target / "old").read_bytes(),
            b"old target survives marker swap",
        )
        _survivor_value, survivor_identity = backup_module._read_json_control(
            survivor
        )
        replacement_details = marker.lstat()
        replacement_identity = [
            int(replacement_details.st_dev),
            int(replacement_details.st_ino),
        ]
        evidence = blocked.exception.cleanup_evidence
        retained_marker = evidence["retained_marker"]
        self.assertIsNone(evidence["marker_path"])
        self.assertEqual(evidence["marker_canonical_path"], str(marker))
        self.assertIsNone(retained_marker["path"])
        self.assertEqual(retained_marker["canonical_path"], str(marker))
        self.assertFalse(retained_marker["canonical_binding"])
        self.assertEqual(
            retained_marker["custody"],
            "name_detached_or_replaced_location_unknown",
        )
        self.assertEqual(
            [retained_marker["device"], retained_marker["inode"]],
            list(survivor_identity),
        )
        self.assertEqual(
            retained_marker["observed_canonical_identity"],
            replacement_identity,
        )
        self.assertIsNone(retained_marker["byte_length"])
        self.assertFalse(evidence["automatic_cleanup"])
        self.assertFalse(evidence["retry_permitted"])
        for retained_tree in evidence["retained_trees"]:
            if retained_tree["path"] is not None:
                details = Path(retained_tree["path"]).lstat()
                self.assertEqual(
                    [int(details.st_dev), int(details.st_ino)],
                    retained_tree["identity"],
                )

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_reconciles_move_when_parent_fsync_fails_after_install(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-post-move-fsync-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-post-move-fsync-target"
        target.mkdir()
        (target / "old").write_bytes(b"old target restored after fsync failure")
        real_adapter = backup_module._darwin_renameatx_noreplace
        real_fsync = os.fsync
        fail_parent_fsync = {"armed": False, "failed": False}

        def arm_after_stage_install(from_fd, from_name, to_fd, to_name):
            result = real_adapter(from_fd, from_name, to_fd, to_name)
            if (
                os.fsdecode(from_name).startswith(".full-data-restore-stage-")
                and os.fsdecode(to_name) == target.name
            ):
                fail_parent_fsync["armed"] = True
            return result

        def fail_once_after_native_move(descriptor):
            if fail_parent_fsync["armed"] and not fail_parent_fsync["failed"]:
                fail_parent_fsync["failed"] = True
                fail_parent_fsync["armed"] = False
                raise OSError(backup_module.errno.EIO, "fixture parent fsync")
            return real_fsync(descriptor)

        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=arm_after_stage_install,
        ), mock.patch(
            "hapa_language.full_data_backup.os.fsync",
            side_effect=fail_once_after_native_move,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertTrue(fail_parent_fsync["failed"])
        self.assertEqual(blocked.exception.code, "restore_install_failed")
        self.assertEqual(
            (target / "old").read_bytes(),
            b"old target restored after fsync failure",
        )
        evidence = blocked.exception.cleanup_evidence
        move = evidence["move_transition"]
        self.assertTrue(move["destination_identity_bound"])
        self.assertFalse(move["parent_durability_confirmed"])
        self.assertEqual(
            evidence["target_semantics"],
            "restore_move_completed_expected_identity_durability_uncertain",
        )
        self.assertFalse(evidence["automatic_cleanup"])
        self.assertFalse(evidence["retry_permitted"])
        roles = {item["role"] for item in evidence["retained_trees"]}
        self.assertIn("failed_install", roles)
        with self.assertRaises(FullDataBackupError) as gated:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            gated.exception.code, "restore_failure_rolled_back_retained"
        )

    def test_committed_cleanup_rechecks_tree_binding_after_marker_publication(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-committed-binding-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-committed-binding-target"
        target.mkdir()
        (target / "old").write_bytes(b"old retained tree")
        restore_identity = hashlib.sha256(
            str(target.absolute()).encode("utf-8")
        ).hexdigest()
        displaced = parent / (
            ".full-data-restore-displaced-" + restore_identity
        )
        survivor = parent / "committed-displaced-survivor"
        real_write = backup_module._write_json_control
        swapped = {"value": False}

        def swap_after_retained_marker(path, value, *, replace_identity=None):
            result = real_write(
                path, value, replace_identity=replace_identity
            )
            if value.get("state") == "committed_retained":
                swapped["value"] = True
                os.replace(str(displaced), str(survivor))
                displaced.mkdir()
                (displaced / "replacement").write_bytes(b"unrelated")
            return result

        with mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=swap_after_retained_marker,
        ):
            committed = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertTrue(swapped["value"])
        self.assertEqual(
            committed["cleanup"]["status"], "committed_with_cleanup_debt"
        )
        retained = committed["cleanup"]["retained_tree"]
        self.assertIsNone(retained["path"])
        self.assertFalse(retained["canonical_binding"])
        survivor_details = survivor.lstat()
        replacement_details = displaced.lstat()
        self.assertEqual(
            [retained["device"], retained["inode"]],
            [int(survivor_details.st_dev), int(survivor_details.st_ino)],
        )
        self.assertEqual(
            retained["observed_canonical_identity"],
            [
                int(replacement_details.st_dev),
                int(replacement_details.st_ino),
            ],
        )
        self.assertIsNone(retained["apparent_bytes"])
        self.assertFalse(committed["cleanup"]["automatic_cleanup"])

    def test_committed_cleanup_refreshes_measurement_after_marker_publication(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-committed-measurement-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-committed-measurement-target"
        target.mkdir()
        (target / "old").write_bytes(b"old retained tree")
        restore_identity = hashlib.sha256(
            str(target.absolute()).encode("utf-8")
        ).hexdigest()
        displaced = parent / (
            ".full-data-restore-displaced-" + restore_identity
        )
        real_write = backup_module._write_json_control
        changed = {"value": False}

        def add_entry_after_retained_marker(
            path, value, *, replace_identity=None
        ):
            result = real_write(
                path, value, replace_identity=replace_identity
            )
            if value.get("state") == "committed_retained":
                changed["value"] = True
                (displaced / "operator-added").write_bytes(b"x" * 8192)
            return result

        with mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=add_entry_after_retained_marker,
        ):
            committed = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertTrue(changed["value"])
        details = displaced.lstat()
        exact = backup_module._retained_tree_storage_receipt(
            displaced,
            expected_identity=(int(details.st_dev), int(details.st_ino)),
        )
        retained = committed["cleanup"]["retained_tree"]
        self.assertTrue(retained["canonical_binding"])
        self.assertEqual(retained["path"], str(displaced))
        self.assertEqual(retained["entry_count"], exact["entry_count"])
        self.assertEqual(retained["apparent_bytes"], exact["apparent_bytes"])
        self.assertEqual(retained["allocated_bytes"], exact["allocated_bytes"])

    def test_committed_cleanup_rechecks_target_after_marker_publication(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-committed-target-binding-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-committed-target-binding-target"
        target.mkdir()
        (target / "old").write_bytes(b"old retained tree")
        installed_survivor = parent / "committed-installed-survivor"
        real_write = backup_module._write_json_control
        swapped = {"value": False}

        def swap_target_after_retained_marker(
            path, value, *, replace_identity=None
        ):
            result = real_write(
                path, value, replace_identity=replace_identity
            )
            if value.get("state") == "committed_retained":
                swapped["value"] = True
                os.replace(str(target), str(installed_survivor))
                target.mkdir()
                (target / "replacement").write_bytes(
                    b"unrelated canonical target"
                )
            return result

        with mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=swap_target_after_retained_marker,
        ):
            committed = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertTrue(swapped["value"])
        self.assertTrue(committed["ok"])
        self.assertTrue(committed["committed"])
        self.assertIsNone(committed["path"])
        cleanup = committed["cleanup"]
        self.assertEqual(cleanup["status"], "committed_with_cleanup_debt")
        self.assertEqual(
            cleanup["code"], "restore_installed_target_identity_drift"
        )
        self.assertFalse(cleanup["identity_bound"])
        self.assertFalse(cleanup["retry_permitted"])
        target_receipt = cleanup["target"]
        self.assertIsNone(target_receipt["path"])
        self.assertFalse(target_receipt["canonical_binding"])
        survivor_details = installed_survivor.lstat()
        replacement_details = target.lstat()
        self.assertEqual(
            target_receipt["expected_identity"],
            [int(survivor_details.st_dev), int(survivor_details.st_ino)],
        )
        self.assertEqual(
            target_receipt["observed_identity"],
            [int(replacement_details.st_dev), int(replacement_details.st_ino)],
        )
        self.assertTrue(cleanup["retained_tree"]["canonical_binding"])
        self.assertTrue(cleanup["retained_marker"]["canonical_binding"])
        self.assertEqual(
            (target / "replacement").read_bytes(),
            b"unrelated canonical target",
        )

    def test_committed_target_swap_returns_no_action_target_evidence(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-committed-target-drift-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-committed-target-drift-target"
        target.mkdir()
        (target / "old").write_bytes(b"old")
        committed = self.fixture.manager.restore(
            created["path"], target, offline=True, replace=True
        )
        installed_survivor = parent / "installed-target-survivor"
        os.replace(str(target), str(installed_survivor))
        target.mkdir()
        (target / "replacement").write_bytes(b"unrelated target")

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertEqual(
            blocked.exception.code, "restore_installed_identity_drift"
        )
        evidence = blocked.exception.cleanup_evidence
        target_evidence = evidence["target"]
        self.assertIsNone(target_evidence["path"])
        self.assertFalse(target_evidence["canonical_binding"])
        survivor_details = installed_survivor.lstat()
        replacement_details = target.lstat()
        self.assertEqual(
            target_evidence["expected_identity"],
            [int(survivor_details.st_dev), int(survivor_details.st_ino)],
        )
        self.assertEqual(
            target_evidence["observed_identity"],
            [
                int(replacement_details.st_dev),
                int(replacement_details.st_ino),
            ],
        )
        self.assertIsNotNone(evidence["retained_marker"])
        self.assertIsNotNone(evidence["retained_trees"])
        self.assertFalse(evidence["automatic_cleanup"])
        self.assertFalse(evidence["retry_permitted"])
        self.assertTrue(committed["cleanup"]["retained_tree"])

    def test_committed_marker_retry_rechecks_target_before_success(self):
        created = self.fixture.create("restore-committed-retry-race-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-committed-retry-race-target"
        target.mkdir()
        (target / "old").write_bytes(b"old target remains retained")
        self.fixture.manager.restore(
            created["path"], target, offline=True, replace=True
        )
        survivor = parent / "restore-committed-retry-race-survivor"
        real_matches = self.fixture.manager._restored_target_matches
        swapped = {"value": False}

        def swap_after_match(path, members):
            result = real_matches(Path(path), members)
            if result and Path(path) == target and not swapped["value"]:
                swapped["value"] = True
                os.replace(str(target), str(survivor))
                target.mkdir()
                (target / "replacement").write_bytes(
                    b"unrelated replacement target"
                )
            return result

        with mock.patch.object(
            self.fixture.manager,
            "_restored_target_matches",
            side_effect=swap_after_match,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertTrue(swapped["value"])
        self.assertEqual(
            blocked.exception.code,
            "restore_idempotent_target_identity_drift",
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertEqual(
            evidence["target_semantics"],
            "committed_verified_target_replaced_no_action",
        )
        self.assertFalse(evidence["identity_bound"])
        self.assertFalse(evidence["retry_permitted"])
        self.assertEqual(
            evidence["retry_mode"], "manual_reconciliation_required"
        )
        self.assertIsNone(evidence["target"]["path"])
        self.assertFalse(evidence["target"]["canonical_binding"])
        self.assertTrue(
            real_matches(
                survivor,
                self.fixture.manager.verify(created["path"])["manifest"][
                    "members"
                ],
            )
        )
        self.assertEqual(
            (target / "replacement").read_bytes(),
            b"unrelated replacement target",
        )

    def test_terminal_retry_returns_fresh_retained_tree_measurement(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-terminal-measurement-source")
        target = Path(self.temporary.name) / "restore-terminal-measurement-target"
        target.mkdir()
        (target / "old").write_bytes(b"old")
        real_move = backup_module._rename_directory_noreplace

        def fail_install(source, destination, **kwargs):
            if ".full-data-restore-stage-" in str(source):
                raise FullDataBackupError(
                    "fixture_terminal_install_failure", "fixture install"
                )
            return real_move(source, destination, **kwargs)

        with mock.patch(
            "hapa_language.full_data_backup._rename_directory_noreplace",
            side_effect=fail_install,
        ):
            with self.assertRaises(FullDataBackupError) as initial:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        stage = next(
            Path(self.temporary.name).glob(".full-data-restore-stage-*")
        )
        (stage / "operator-added-after-terminal").write_bytes(b"x" * 10000)
        details = stage.lstat()
        exact = backup_module._retained_tree_storage_receipt(
            stage,
            expected_identity=(int(details.st_dev), int(details.st_ino)),
        )

        with self.assertRaises(FullDataBackupError) as retried:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertEqual(
            retried.exception.code,
            "restore_install_failure_rolled_back_retained",
        )
        stage_receipt = next(
            item
            for item in retried.exception.cleanup_evidence["retained_trees"]
            if item["role"] == "staged_restore"
        )
        self.assertEqual(stage_receipt["entry_count"], exact["entry_count"])
        self.assertEqual(
            stage_receipt["apparent_bytes"], exact["apparent_bytes"]
        )
        self.assertEqual(
            stage_receipt["allocated_bytes"], exact["allocated_bytes"]
        )
        self.assertEqual(
            [stage_receipt["device"], stage_receipt["inode"]],
            [int(details.st_dev), int(details.st_ino)],
        )
        self.assertGreater(
            stage_receipt["apparent_bytes"],
            initial.exception.cleanup_evidence["retained_trees"][0][
                "apparent_bytes"
            ],
        )

    def test_terminal_tree_drift_keeps_target_custody_evidence(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-terminal-tree-drift-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-terminal-tree-drift-target"
        target.mkdir()
        (target / "old").write_bytes(b"old target remains bound")
        real_move = backup_module._rename_directory_noreplace

        def fail_install(source, destination, **kwargs):
            if ".full-data-restore-stage-" in str(source):
                raise FullDataBackupError(
                    "fixture_terminal_install_failure", "fixture install"
                )
            return real_move(source, destination, **kwargs)

        with mock.patch(
            "hapa_language.full_data_backup._rename_directory_noreplace",
            side_effect=fail_install,
        ):
            with self.assertRaises(FullDataBackupError):
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        stage = next(parent.glob(".full-data-restore-stage-*"))
        survivor = parent / "terminal-tree-drift-survivor"
        real_receipt = backup_module._retained_tree_identity_receipt
        swapped = {"value": False}

        def swap_before_receipt(path, *, expected_identity, role):
            if Path(path) == stage and not swapped["value"]:
                swapped["value"] = True
                os.replace(str(stage), str(survivor))
                stage.mkdir()
                (stage / "replacement").write_bytes(b"unrelated stage")
            return real_receipt(
                path,
                expected_identity=expected_identity,
                role=role,
            )

        with mock.patch(
            "hapa_language.full_data_backup._retained_tree_identity_receipt",
            side_effect=swap_before_receipt,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertTrue(swapped["value"])
        self.assertEqual(
            blocked.exception.code, "restore_retained_tree_identity_drift"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertEqual(evidence["target"]["path"], str(target))
        self.assertTrue(evidence["target"]["canonical_binding"])
        retained = evidence["retained_trees"][0]
        self.assertIsNone(retained["path"])
        self.assertFalse(retained["canonical_binding"])
        self.assertTrue(evidence["retained_marker"]["canonical_binding"])
        self.assertEqual(
            (target / "old").read_bytes(), b"old target remains bound"
        )

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin renameatx_np")
    def test_restore_source_name_swap_reports_uncertain_move_semantics(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-source-name-swap-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-source-name-swap-target"
        target.mkdir()
        (target / "old").write_bytes(b"expected old target")
        survivor = parent / "expected-old-target-survivor"
        real_adapter = backup_module._darwin_renameatx_noreplace
        swapped = {"value": False}

        def swap_source_before_native(from_fd, from_name, to_fd, to_name):
            if (
                os.fsdecode(from_name) == target.name
                and os.fsdecode(to_name).startswith(
                    ".full-data-restore-displaced-"
                )
            ):
                swapped["value"] = True
                os.replace(str(target), str(survivor))
                target.mkdir()
                (target / "unrelated").write_bytes(b"source replacement")
            return real_adapter(from_fd, from_name, to_fd, to_name)

        with mock.patch(
            "hapa_language.full_data_backup._darwin_renameatx_noreplace",
            side_effect=swap_source_before_native,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertTrue(swapped["value"])
        self.assertEqual(blocked.exception.code, "restore_displacement_failed")
        self.assertEqual(
            (survivor / "old").read_bytes(), b"expected old target"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertEqual(
            evidence["target_semantics"],
            "restore_move_completed_unexpected_identity_state_uncertain",
        )
        move = evidence["move_transition"]
        self.assertFalse(move["destination_identity_bound"])
        self.assertIsNone(move["destination_path"])
        self.assertFalse(evidence["automatic_cleanup"])
        self.assertFalse(evidence["retry_permitted"])

    def test_restore_cleanup_route_matrix_never_deletes_name_replacements(self):
        from hapa_language import full_data_backup as backup_module

        restore_source = inspect.getsource(FullDataBackupManager.restore)
        self.assertNotIn("_unlink_owned_file(", restore_source)
        self.assertNotIn("_strict_remove_tree(", restore_source)

        marker_routes = (
            "prepared_recovery_marker",
            "displaced_recovery_marker",
            "installed_recovery_marker",
            "committed_recovery_marker",
            "prepared_collision_marker",
            "install_failure_marker",
            "post_install_rollback_marker",
            "fallback_rollback_marker",
        )
        for route in marker_routes:
            with self.subTest(route=route):
                route_root = Path(self.temporary.name) / ("matrix-" + route)
                route_root.mkdir()
                target = route_root / "valid-target"
                target.mkdir()
                target_sentinel = target / "semantic-target"
                target_sentinel.write_bytes(b"valid target remains")
                marker = route_root / "restore-control.json"
                marker_identity = backup_module._write_json_control(
                    marker, {"route": route, "state": "active"}
                )
                survivor = route_root / "owned-control-survivor.json"
                replacement_bytes = (
                    "replacement:%s\n" % route
                ).encode("utf-8")
                real_write = os.write
                replaced = {"value": False}

                def replace_name_then_append(descriptor, value):
                    if not replaced["value"]:
                        replaced["value"] = True
                        os.replace(str(marker), str(survivor))
                        marker.write_bytes(replacement_bytes)
                        os.chmod(marker, 0o600)
                    return real_write(descriptor, value)

                with mock.patch(
                    "hapa_language.full_data_backup.os.write",
                    side_effect=replace_name_then_append,
                ):
                    with self.assertRaises(FullDataBackupError) as blocked:
                        backup_module._write_json_control(
                            marker,
                            {"route": route, "state": "retained"},
                            replace_identity=marker_identity,
                        )
                self.assertEqual(
                    blocked.exception.code, "operation_marker_identity_drift"
                )
                self.assertEqual(marker.read_bytes(), replacement_bytes)
                recovered, recovered_identity = backup_module._read_json_control(
                    survivor
                )
                self.assertEqual(recovered["route"], route)
                self.assertEqual(recovered["state"], "retained")
                self.assertEqual(recovered_identity, marker_identity)
                self.assertEqual(
                    target_sentinel.read_bytes(), b"valid target remains"
                )

        tree_routes = (
            ("installed_recovery_quarantine", "uncommitted_install"),
            ("post_install_failed_install", "failed_install"),
            ("new_target_failed_install", "failed_install_at_target"),
            ("preinstall_stage", "staged_restore"),
        )
        for route, role in tree_routes:
            with self.subTest(route=route):
                route_root = Path(self.temporary.name) / ("matrix-" + route)
                route_root.mkdir()
                target = route_root / "valid-target"
                target.mkdir()
                target_sentinel = target / "semantic-target"
                target_sentinel.write_bytes(b"valid target remains")
                owned = route_root / (
                    ".full-data-restore-stage-owned"
                    if role == "staged_restore"
                    else ".full-data-restore-failed-install-owned"
                )
                owned.mkdir()
                (owned / "operation-owned").write_bytes(b"owned tree")
                details = owned.lstat()
                identity = (int(details.st_dev), int(details.st_ino))
                survivor = route_root / "owned-tree-survivor"
                replacement_bytes = ("replacement:%s" % route).encode("utf-8")
                real_require = backup_module._require_path_identity
                raced = {"value": False}

                def replace_after_validation(path, expected, *, kind, code):
                    real_require(path, expected, kind=kind, code=code)
                    if Path(path) == owned and not raced["value"]:
                        raced["value"] = True
                        os.replace(str(owned), str(survivor))
                        owned.mkdir()
                        (owned / "replacement").write_bytes(replacement_bytes)

                with mock.patch(
                    "hapa_language.full_data_backup._require_path_identity",
                    side_effect=replace_after_validation,
                ):
                    with self.assertRaises(FullDataBackupError) as blocked:
                        backup_module._retained_tree_identity_receipt(
                            owned,
                            expected_identity=identity,
                            role=role,
                        )
                self.assertEqual(
                    blocked.exception.code,
                    "restore_cleanup_debt_identity_drift",
                )
                self.assertEqual(
                    (owned / "replacement").read_bytes(), replacement_bytes
                )
                self.assertEqual(
                    (survivor / "operation-owned").read_bytes(), b"owned tree"
                )
                self.assertEqual(
                    target_sentinel.read_bytes(), b"valid target remains"
                )

    def test_retained_tree_measurement_fails_closed_on_concurrent_change(self):
        from hapa_language import full_data_backup as backup_module

        root = Path(self.temporary.name) / "retained-measurement-race"
        root.mkdir()
        member = root / "member"
        member.write_bytes(b"before")
        details = root.lstat()
        identity = (int(details.st_dev), int(details.st_ino))
        real_scandir = os.scandir
        scans = {"root": 0}

        def mutate_before_final_inventory(path):
            if Path(path) == root:
                scans["root"] += 1
                if scans["root"] == 2:
                    member.write_bytes(b"after-concurrent-change")
            return real_scandir(path)

        with mock.patch(
            "hapa_language.full_data_backup.os.scandir",
            side_effect=mutate_before_final_inventory,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                backup_module._retained_tree_storage_receipt(
                    root, expected_identity=identity
                )
        self.assertEqual(
            blocked.exception.code,
            "restore_retained_tree_measurement_drift",
        )
        self.assertEqual(member.read_bytes(), b"after-concurrent-change")

    def test_capacity_control_is_disjoint_from_backup_and_restore_targets(self):
        root = Path(self.temporary.name)
        destination = root / "replaceable-backup"
        create_manager = FullDataBackupManager(
            self.fixture.state,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            reserve_bytes=0,
            max_logical_bytes=32 * 1024 * 1024,
            capacity_control_root=destination / "capacity-control",
        )
        with self.assertRaises(FullDataBackupError) as create_overlap:
            create_manager.create(
                destination,
                operation_id="capacity-overlap-create",
                copy_strategy="byte_copy",
            )
        self.assertEqual(
            create_overlap.exception.code, "capacity_control_output_overlap"
        )
        self.assertFalse(destination.exists())

        created = self.fixture.create("control-overlap-source")
        target = root / "replaceable-restore"
        restore_manager = FullDataBackupManager(
            self.fixture.state,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            reserve_bytes=0,
            max_logical_bytes=32 * 1024 * 1024,
            capacity_control_root=target / "capacity-control",
        )
        with self.assertRaises(FullDataBackupError) as restore_overlap:
            restore_manager.restore(created["path"], target, offline=True)
        self.assertEqual(
            restore_overlap.exception.code, "capacity_control_restore_overlap"
        )
        self.assertFalse(target.exists())

        external_control = root / "external-source-control"
        external_control.mkdir()
        nested_catalog = external_control / "wikidict.json"
        nested_catalog.write_bytes(self.fixture.wikidict_catalog.read_bytes())
        with self.assertRaises(FullDataBackupError) as source_overlap:
            FullDataBackupManager(
                self.fixture.state,
                catalog_paths={
                    "wikidict": nested_catalog,
                    "evidence": self.fixture.evidence_catalog,
                },
                reserve_bytes=0,
                max_logical_bytes=32 * 1024 * 1024,
                capacity_control_root=external_control,
            )
        self.assertEqual(
            source_overlap.exception.code, "capacity_control_source_overlap"
        )

        nested_receipts = external_control / "query-receipts"
        nested_receipts.mkdir()
        with self.assertRaises(FullDataBackupError) as receipt_overlap:
            FullDataBackupManager(
                self.fixture.state,
                catalog_paths={
                    "wikidict": self.fixture.wikidict_catalog,
                    "evidence": self.fixture.evidence_catalog,
                },
                receipt_roots={"query": nested_receipts},
                reserve_bytes=0,
                max_logical_bytes=32 * 1024 * 1024,
                capacity_control_root=external_control,
            )
        self.assertEqual(
            receipt_overlap.exception.code, "capacity_control_source_overlap"
        )

        nested_private = external_control / "private-annotations"
        nested_private.mkdir()
        with self.assertRaises(FullDataBackupError) as private_overlap:
            FullDataBackupManager(
                self.fixture.state,
                catalog_paths={
                    "wikidict": self.fixture.wikidict_catalog,
                    "evidence": self.fixture.evidence_catalog,
                },
                private_annotation_root=nested_private,
                reserve_bytes=0,
                max_logical_bytes=32 * 1024 * 1024,
                capacity_control_root=external_control,
            )
        self.assertEqual(
            private_overlap.exception.code, "capacity_control_source_overlap"
        )

        restore_control = Path(created["path"])
        restore_bundle_manager = FullDataBackupManager(
            self.fixture.state,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            reserve_bytes=0,
            max_logical_bytes=32 * 1024 * 1024,
            capacity_control_root=restore_control,
        )
        with self.assertRaises(FullDataBackupError) as bundle_overlap:
            restore_bundle_manager.restore(
                created["path"], root / "bundle-overlap-target", offline=True
            )
        self.assertEqual(
            bundle_overlap.exception.code,
            "capacity_control_restore_bundle_overlap",
        )

    def test_exact_bundle_and_destructive_network_disabled_restore(self):
        created = self.fixture.create("full-data")
        self.assertTrue(created["ok"])
        verified = self.fixture.manager.verify(created["path"])
        self.assertTrue(verified["ok"], verified["errors"])
        manifest = verified["manifest"]
        self.assertEqual(manifest["format"], FULL_DATA_BACKUP_FORMAT)
        self.assertEqual(
            manifest["storage"]["truth"],
            "same_device_copy_not_device_loss_protection",
        )
        self.assertEqual(manifest["artifact_closure"]["objects"], 1)
        self.assertEqual(manifest["acquisition_closure"]["logical_objects"], 3)
        self.assertEqual(manifest["acquisition_closure"]["license_members"], 1)
        self.assertEqual(manifest["acquisition_closure"]["readme_members"], 1)
        capacity = manifest["capacity"]
        self.assertEqual(
            capacity["schema"], "hapa.language.full-data-capacity-receipt.v3"
        )
        self.assertEqual(
            capacity["logical_size_ceiling_bytes"], 32 * 1024 * 1024
        )
        self.assertEqual(
            capacity["absolute_supported_ceiling_bytes"],
            ABSOLUTE_MAX_LOGICAL_BYTES,
        )
        self.assertLessEqual(
            capacity["logical_bytes_estimate"],
            capacity["logical_size_ceiling_bytes"],
        )
        self.assertTrue(capacity["logical_size_within_ceiling"])
        self.assertTrue(capacity["live_free_space_sufficient"])
        self.assertTrue(
            capacity["free_space_measured_independently_from_logical_ceiling"]
        )
        self.assertIsNone(capacity["rejection_reason"])
        self.assertTrue(capacity["ok"])
        self.assertEqual(
            capacity["build_peak_bytes"], capacity["logical_bytes_estimate"]
        )
        self.assertTrue(capacity["immediate_reserve_sufficient"])
        self.assertTrue(capacity["shared_reservation_recorded"])
        self.assertEqual(
            capacity["reservation_receipt_authority_scope"],
            "embedded_receipt_self_consistency_only_not_live_ledger_or_operation_authority",
        )
        self.assertRegex(capacity["reservation_receipt_sha256"], r"^[0-9a-f]{64}$")
        bound_reservation = capacity["reservation_receipt"]
        self.assertEqual(
            capacity["reservation_receipt_sha256"],
            sha_json(
                {
                    key: value
                    for key, value in bound_reservation.items()
                    if key != "receipt_sha256"
                }
            ),
        )
        scopes = {member["scope"] for member in manifest["members"]}
        self.assertTrue(
            {
                "raw_artifact_object",
                "raw_artifact_metadata",
                "acquisition_job_receipt",
                "corpus_sqlite_backup_image",
                "source_catalog",
                "slice_receipt",
                "current_receipt",
                "diff_receipt",
                "query_receipt",
                "private_event_ledger_sqlite_backup_image",
                "public_event_ledger_sqlite_backup_image",
                "card_plane_sqlite_backup_image",
            }.issubset(scopes)
        )
        self.assertEqual(
            manifest["protection"]["bundle"], "plaintext-owner-selected-copy"
        )
        self.assertTrue(manifest["protection"]["contains_private_data"])
        manifest_text = canonical_json(manifest)
        self.assertNotIn("BOOTSTRAP_SECRET_MUST_NOT_LEAVE_STATE", manifest_text)
        self.assertNotIn(self.fixture.unrelated["digest"], manifest_text)
        self.assertNotIn(self.fixture.unrelated_canary.decode("ascii"), manifest_text)
        expected_claims = verified["corpus_recovery_claims"]
        self.assertFalse(expected_claims["planes"]["snapshot"]["empty"])
        self.assertFalse(expected_claims["planes"]["import"]["empty"])
        self.assertFalse(expected_claims["planes"]["coverage"]["empty"])
        self.assertFalse(expected_claims["planes"]["search"]["empty"])
        self.assertTrue(expected_claims["planes"]["opportunity"]["empty"])
        self.assertTrue(expected_claims["planes"]["decision"]["empty"])

        shutil.rmtree(self.fixture.state)
        with mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network forbidden")
        ):
            restored = self.fixture.manager.restore(
                created["path"], self.fixture.state, offline=True
            )
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["corpus_recovery_claims"], expected_claims)
        self.assertIn("opportunity", restored["empty_planes"])
        self.assertIn("decision", restored["empty_planes"])
        reopened = CorpusStore(self.fixture.state)
        try:
            self.assertTrue(reopened.integrity_audit()["ok"])
            self.assertEqual(
                [row["display_text"] for row in reopened.search_titles("en", "he")],
                ["hello"],
            )
        finally:
            reopened.close()
        restored_object = (
            self.fixture.state
            / "artifacts"
            / "raw"
            / "sha256"
            / self.fixture.content_sha256[:2]
            / self.fixture.content_sha256
        )
        self.assertEqual(restored_object.read_bytes(), self.fixture.content)
        self.assertTrue(
            (self.fixture.state / "resources" / "catalogs" / "wikidict.json").is_file()
        )

    def test_populated_decision_jobs_and_index_survive_restore_and_rebuild(self):
        populated = self.fixture.populate_data_foundation()
        created = self.fixture.create("populated-data-foundation")
        verified = self.fixture.manager.verify(created["path"])
        self.assertTrue(verified["ok"], verified["errors"])
        self.assertEqual(
            verified["application_recovery_audit"]["partitions"]["private"][
                "events_checked"
            ],
            2,
        )
        self.assertEqual(
            verified["data_foundation_job_audit"]["job_count"], 1
        )
        self.assertEqual(
            verified["opportunity_index_audit"]["counts"],
            {"lexical_senses": 2, "usage_evidence": 1, "alignment_edges": 1},
        )
        scopes = {row["scope"] for row in verified["manifest"]["members"]}
        self.assertIn("data_foundation_job_receipt", scopes)
        self.assertIn("opportunity_evidence_sqlite_backup_image", scopes)

        shutil.rmtree(self.fixture.state)
        restored = self.fixture.manager.restore(
            created["path"], self.fixture.state, offline=True
        )
        self.assertTrue(restored["ok"])
        self.assertEqual(
            restored["application_recovery_audit"],
            verified["application_recovery_audit"],
        )
        self.assertTrue(
            (self.fixture.state / "database" / "private.sqlite3").is_file()
        )
        self.assertTrue(
            (self.fixture.state / "database" / "public.sqlite3").is_file()
        )
        self.assertTrue(
            (self.fixture.state / "card-plane" / "outbox.sqlite3").is_file()
        )

        storage = Storage(self.fixture.state)
        corpus = CorpusStore(self.fixture.state)
        try:
            registry = OpportunityDecisionRegistry(storage, corpus)
            history = registry.history(decision_opportunity()["opportunity_id"])
            self.assertEqual(
                [row["action"]["sequence"] for row in history], [1, 2]
            )
            connection = corpus.connect()
            try:
                connection.execute(
                    "DELETE FROM opportunity_triage_inputs WHERE opportunity_id=?",
                    (decision_opportunity()["opportunity_id"],),
                )
                connection.commit()
            finally:
                connection.close()
            rebuilt = registry.rebuild_projection(
                decision_opportunity()["opportunity_id"]
            )
            self.assertEqual(rebuilt["decision_count"], 2)
            self.assertEqual(rebuilt["applied_count"], 2)
            self.assertTrue(
                registry.audit(decision_opportunity()["opportunity_id"])["ok"]
            )
            self.assertEqual(
                registry._corpus_current(decision_opportunity()["opportunity_id"])[
                    "triage_status"
                ],
                "card_candidate_ready",
            )
        finally:
            corpus.close()

        index = OpportunityEvidenceIndex(
            self.fixture.state / "data-foundation" / "opportunity-evidence.sqlite",
            mode="synthetic_fixture",
        )
        self.assertEqual(
            index.get_sense(populated["sense"]["sense_id"])["lemma_text"],
            "restore",
        )
        self.assertEqual(
            index.get_usage(populated["usage"]["usage_id"])["sense_id"],
            populated["sense"]["sense_id"],
        )
        self.assertEqual(
            index.get_alignment(populated["alignment"]["alignment_id"])[
                "relationship"
            ],
            "exact",
        )
        restored_job = json.loads(
            next((self.fixture.state / "data-foundation" / "jobs").glob("*.json"))
            .read_text(encoding="utf-8")
        )
        self.assertEqual(restored_job, populated["job"])

    def test_coherently_rehashed_job_and_index_tamper_fail_closed(self):
        self.fixture.populate_data_foundation()
        cases = {
            "job": ("data_foundation_job_receipt", "data_foundation_job_invalid"),
            "index": (
                "opportunity_evidence_sqlite_backup_image",
                "opportunity_index_schema_invalid",
            ),
        }
        for kind, (scope_name, expected_error) in cases.items():
            with self.subTest(kind=kind):
                created = self.fixture.create("semantic-data-foundation-" + kind)
                bundle = Path(created["path"])
                verified = self.fixture.manager.verify(bundle)
                manifest = verified["manifest"]
                target_member = next(
                    row
                    for row in manifest["members"]
                    if row["scope"] == scope_name
                )
                target = bundle / "members" / target_member["path"]
                if kind == "job":
                    value = json.loads(target.read_text(encoding="utf-8"))
                    value["result"]["decision_version"] = 3
                    target.write_bytes(
                        (canonical_json(value) + "\n").encode("utf-8")
                    )
                else:
                    connection = sqlite3.connect(str(target))
                    try:
                        connection.execute("PRAGMA journal_mode=DELETE")
                        connection.execute("DROP TRIGGER lexical_senses_no_update")
                        connection.commit()
                    finally:
                        connection.close()
                encoded = target.read_bytes()
                target_member["sha256"] = sha(encoded)
                target_member["byte_length"] = len(encoded)
                target_member["allocated_bytes"] = target.stat().st_blocks * 512
                scope = target_member["scope"]
                manifest["scope_summary"][scope]["logical_bytes"] = sum(
                    row["byte_length"]
                    for row in manifest["members"]
                    if row["scope"] == scope
                )
                manifest["scope_summary"][scope]["allocated_bytes"] = sum(
                    row["allocated_bytes"]
                    for row in manifest["members"]
                    if row["scope"] == scope
                )
                manifest["copy_summary"]["logical_bytes"] = sum(
                    row["byte_length"] for row in manifest["members"]
                )
                manifest["copy_summary"]["allocated_bytes_reported"] = sum(
                    row["allocated_bytes"] for row in manifest["members"]
                )
                manifest_encoded = (canonical_json(manifest) + "\n").encode("utf-8")
                (bundle / "manifest.json").write_bytes(manifest_encoded)
                (bundle / "manifest.sha256").write_text(
                    sha(manifest_encoded) + "\n", encoding="ascii"
                )
                result = self.fixture.manager.verify(bundle)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["errors"][0]["error"], expected_error)

    def test_tamper_missing_extra_symlink_hardlink_fifo_and_path_escape_fail(self):
        cases = ("tamper", "missing", "extra", "symlink", "hardlink", "fifo", "escape")
        for case in cases:
            with self.subTest(case=case):
                created = self.fixture.create("adversarial-" + case)
                bundle = Path(created["path"])
                verified = self.fixture.manager.verify(bundle)
                self.assertTrue(verified["ok"])
                first = verified["manifest"]["members"][0]
                member = bundle / "members" / first["path"]
                if case == "tamper":
                    with member.open("ab") as handle:
                        handle.write(b"tamper")
                elif case == "missing":
                    member.unlink()
                elif case == "extra":
                    (bundle / "members" / "extra.bin").write_bytes(b"extra")
                elif case == "symlink":
                    external = Path(self.temporary.name) / "symlink-target"
                    shutil.copy2(member, external)
                    member.unlink()
                    os.symlink(external, member)
                elif case == "hardlink":
                    external = Path(self.temporary.name) / "hardlink-target"
                    shutil.copy2(member, external)
                    member.unlink()
                    os.link(external, member)
                elif case == "fifo":
                    os.mkfifo(bundle / "members" / "unexpected-fifo")
                else:
                    manifest_path = bundle / "manifest.json"
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    manifest["members"][0]["path"] = "../escape"
                    encoded = (canonical_json(manifest) + "\n").encode("utf-8")
                    manifest_path.write_bytes(encoded)
                    (bundle / "manifest.sha256").write_text(
                        sha(encoded) + "\n", encoding="ascii"
                    )
                result = self.fixture.manager.verify(bundle)
                self.assertFalse(result["ok"], result)

    def test_coherent_outer_rehash_cannot_hide_receipt_or_metadata_tamper(self):
        for target_kind in ("receipt", "metadata"):
            with self.subTest(target_kind=target_kind):
                created = self.fixture.create("semantic-" + target_kind)
                bundle = Path(created["path"])
                verification = self.fixture.manager.verify(bundle)
                manifest = verification["manifest"]
                if target_kind == "receipt":
                    target_member = next(
                        row for row in manifest["members"] if row["scope"] == "acquisition_job_receipt"
                    )
                    target = bundle / "members" / target_member["path"]
                    value = json.loads(target.read_text(encoding="utf-8"))
                    value["receipt_digest"] = "f" * 64
                else:
                    target_member = next(
                        row for row in manifest["members"] if row["scope"] == "raw_artifact_metadata"
                    )
                    target = bundle / "members" / target_member["path"]
                    value = json.loads(target.read_text(encoding="utf-8"))
                    value["license"]["identifier"] = "BAD-1.0"
                    value["record_digest"] = _record_digest(value)
                encoded = (canonical_json(value) + "\n").encode("utf-8")
                target.write_bytes(encoded)
                target_member["sha256"] = sha(encoded)
                target_member["byte_length"] = len(encoded)
                target_member["allocated_bytes"] = target.stat().st_blocks * 512
                scope = target_member["scope"]
                manifest["scope_summary"][scope]["logical_bytes"] = sum(
                    row["byte_length"] for row in manifest["members"] if row["scope"] == scope
                )
                manifest["scope_summary"][scope]["allocated_bytes"] = sum(
                    row["allocated_bytes"] for row in manifest["members"] if row["scope"] == scope
                )
                manifest["copy_summary"]["logical_bytes"] = sum(
                    row["byte_length"] for row in manifest["members"]
                )
                manifest["copy_summary"]["allocated_bytes_reported"] = sum(
                    row["allocated_bytes"] for row in manifest["members"]
                )
                manifest_path = bundle / "manifest.json"
                manifest_encoded = (canonical_json(manifest) + "\n").encode("utf-8")
                manifest_path.write_bytes(manifest_encoded)
                (bundle / "manifest.sha256").write_text(
                    sha(manifest_encoded) + "\n", encoding="ascii"
                )
                result = self.fixture.manager.verify(bundle)
                self.assertFalse(result["ok"], result)
                self.assertIn(
                    result["errors"][0]["error"],
                    {
                        "acquisition_receipt_invalid",
                        "artifact_lineage_mismatch",
                    },
                )

    def test_capacity_receipt_hash_is_not_accepted_without_exact_binding(self):
        created = self.fixture.create("capacity-binding-tamper")
        bundle = Path(created["path"])
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["capacity"]["reservation_receipt_sha256"] = "f" * 64
        encoded = (canonical_json(manifest) + "\n").encode("utf-8")
        manifest_path.write_bytes(encoded)
        (bundle / "manifest.sha256").write_text(
            hashlib.sha256(encoded).hexdigest() + "\n", encoding="ascii"
        )
        verified = self.fixture.manager.verify(bundle)
        self.assertFalse(verified["ok"])
        self.assertEqual(verified["errors"], [{"error": "capacity_claim_invalid"}])

    def test_coherent_receipt_replacement_is_explicitly_not_offline_authority(self):
        created = self.fixture.create("capacity-authority-scope")
        bundle = Path(created["path"])
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        receipt = manifest["capacity"]["reservation_receipt"]
        receipt["operation_id"] = "coherent-replacement-operation"
        receipt["operation_type"] = "coherent_replacement"
        receipt["idempotency_key"] = "coherent-replacement-key"
        receipt["device"] = {
            "filesystem_device": receipt["device"]["filesystem_device"] + 1,
            "device_key": "b" * 64,
        }
        receipt["receipt_sha256"] = sha_json(
            {
                key: value
                for key, value in receipt.items()
                if key != "receipt_sha256"
            }
        )
        manifest["capacity"]["reservation_receipt_sha256"] = receipt[
            "receipt_sha256"
        ]
        manifest["operation_id"] = receipt["operation_id"]
        encoded = (canonical_json(manifest) + "\n").encode("utf-8")
        manifest_path.write_bytes(encoded)
        (bundle / "manifest.sha256").write_text(
            sha(encoded) + "\n", encoding="ascii"
        )

        verified = self.fixture.manager.verify(bundle)
        self.assertTrue(verified["ok"], verified["errors"])
        self.assertEqual(
            verified["capacity_verification_authority"],
            "embedded_receipt_self_consistency_only_not_live_ledger_or_operation_authority",
        )
        self.assertEqual(
            verified["manifest"]["capacity"][
                "reservation_receipt_authority_scope"
            ],
            verified["capacity_verification_authority"],
        )

    def test_backup_publication_rolls_back_when_capacity_close_fails(self):
        destination = Path(self.temporary.name) / "backup-close-failure"
        real_close = CapacityReservation.close
        calls = {"count": 0}

        def fail_once(lease):
            calls["count"] += 1
            if calls["count"] == 1:
                raise CapacityReservationError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )
            return real_close(lease)

        with mock.patch.object(CapacityReservation, "close", new=fail_once):
            with self.assertRaises(CapacityReservationError) as failed:
                self.fixture.manager.create(
                    destination,
                    operation_id="backup-close-failure",
                    copy_strategy="byte_copy",
                )
        self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
        self.assertFalse(destination.exists())
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-stage-*")), []
        )
        self.assertEqual(calls["count"], 2)

    def test_initial_stage_capacity_failure_removes_attempt_owned_stage(self):
        parent = Path(self.temporary.name)
        destination = parent / "initial-stage-capacity-failure"
        before = {}
        real_progress = FullDataBackupManager._capacity_progress

        def fail_after_mkdtemp(capacity_lease, *, force=False):
            if force and list(parent.glob(".full-data-stage-*")):
                before.update(
                    {
                        path.relative_to(parent).as_posix(): path.read_bytes()
                        for root in (
                            self.fixture.state,
                            self.fixture.catalog_root,
                        )
                        for path in root.rglob("*")
                        if path.is_file() and not path.is_symlink()
                    }
                )
                raise FullDataBackupError(
                    "capacity_reserve_breached",
                    "fixture failure immediately after stage creation",
                )
            return real_progress(capacity_lease, force=force)

        with mock.patch.object(
            FullDataBackupManager,
            "_capacity_progress",
            side_effect=fail_after_mkdtemp,
        ):
            with self.assertRaises(FullDataBackupError) as failed:
                self.fixture.manager.create(
                    destination,
                    operation_id="initial-stage-capacity-failure",
                    copy_strategy="byte_copy",
                )
        self.assertEqual(failed.exception.code, "capacity_reserve_breached")
        self.assertFalse(destination.exists())
        self.assertEqual(list(parent.glob(".full-data-stage-*")), [])
        after = {
            path.relative_to(parent).as_posix(): path.read_bytes()
            for root in (self.fixture.state, self.fixture.catalog_root)
            for path in root.rglob("*")
            if path.is_file() and not path.is_symlink()
        }
        self.assertEqual(after, before)

    def test_initial_stage_cleanup_preserves_concurrent_replacement(self):
        parent = Path(self.temporary.name)
        destination = parent / "initial-stage-replacement"
        evidence = {}

        def replace_stage_then_fail(_capacity_lease, *, force=False):
            stages = [
                path
                for path in parent.glob(".full-data-stage-*")
                if path.is_dir()
            ]
            if force and stages and not evidence:
                stage = stages[0]
                survivor = parent / (stage.name + "-attempt-owned")
                os.replace(str(stage), str(survivor))
                stage.mkdir()
                sentinel = stage / "unrelated"
                sentinel.write_bytes(b"preserve replacement")
                evidence.update(
                    stage=stage, survivor=survivor, sentinel=sentinel
                )
                raise FullDataBackupError(
                    "capacity_reserve_breached",
                    "fixture failure after concurrent replacement",
                )
            return {"ok": True}

        with mock.patch.object(
            FullDataBackupManager,
            "_capacity_progress",
            side_effect=replace_stage_then_fail,
        ):
            with self.assertRaises(FullDataBackupError) as failed:
                self.fixture.manager.create(
                    destination,
                    operation_id="initial-stage-replacement",
                    copy_strategy="byte_copy",
                )
        self.assertEqual(
            failed.exception.code, "backup_initialization_cleanup_failed"
        )
        self.assertEqual(
            failed.exception.original_error_code, "capacity_reserve_breached"
        )
        self.assertEqual(
            evidence["sentinel"].read_bytes(), b"preserve replacement"
        )
        self.assertTrue(evidence["survivor"].is_dir())

    def test_backup_rollback_preserves_concurrent_destination_replacement(self):
        destination = Path(self.temporary.name) / "backup-replacement"
        survivor = Path(self.temporary.name) / "backup-replacement-attempt-owned"
        real_close = CapacityReservation.close
        calls = {"count": 0}

        def replace_then_fail(lease):
            calls["count"] += 1
            if calls["count"] == 1:
                self.assertTrue(destination.is_dir())
                os.replace(str(destination), str(survivor))
                destination.mkdir()
                (destination / "unrelated").write_bytes(
                    b"preserve destination replacement"
                )
                raise CapacityReservationError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )
            return real_close(lease)

        with mock.patch.object(CapacityReservation, "close", new=replace_then_fail):
            with self.assertRaises(FullDataBackupError) as failed:
                self.fixture.manager.create(
                    destination,
                    operation_id="backup-replacement",
                    copy_strategy="byte_copy",
                )
        self.assertEqual(
            failed.exception.code, "backup_publication_rollback_failed"
        )
        self.assertEqual(
            (destination / "unrelated").read_bytes(),
            b"preserve destination replacement",
        )
        self.assertTrue(survivor.is_dir())

    def test_capacity_idempotence_stale_cleanup_storage_truth_and_crash_cleanup(self):
        default_manager = FullDataBackupManager(
            self.fixture.state,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            capacity_control_root=Path(self.temporary.name) / "capacity-control",
        )
        self.assertEqual(DEFAULT_MAX_LOGICAL_BYTES, 256 * 1024 * 1024 * 1024)
        self.assertEqual(ABSOLUTE_MAX_LOGICAL_BYTES, DEFAULT_MAX_LOGICAL_BYTES)
        self.assertEqual(DEFAULT_RESERVE_BYTES, 64 * 1024 * 1024 * 1024)
        self.assertEqual(default_manager.max_logical_bytes, DEFAULT_MAX_LOGICAL_BYTES)
        self.assertEqual(default_manager.reserve_bytes, DEFAULT_RESERVE_BYTES)
        with self.assertRaises(FullDataBackupError) as unsupported:
            FullDataBackupManager(
                self.fixture.state,
                max_logical_bytes=ABSOLUTE_MAX_LOGICAL_BYTES + 1,
            )
        self.assertEqual(unsupported.exception.code, "invalid_limit")

        tiny_ceiling = FullDataBackupManager(
            self.fixture.state,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            reserve_bytes=0,
            max_logical_bytes=1,
            capacity_control_root=Path(self.temporary.name) / "capacity-control",
        )
        with self.assertRaises(FullDataBackupError) as size_blocked:
            tiny_ceiling.create(
                Path(self.temporary.name) / "ceiling-blocked",
                operation_id="ceiling-blocked",
                copy_strategy="byte_copy",
            )
        self.assertEqual(size_blocked.exception.code, "backup_limit_exceeded")
        size_receipt = size_blocked.exception.capacity_receipt
        self.assertIsNotNone(size_receipt)
        self.assertEqual(size_receipt["logical_size_ceiling_bytes"], 1)
        self.assertGreater(size_receipt["logical_bytes_estimate"], 1)
        self.assertFalse(size_receipt["logical_size_within_ceiling"])
        self.assertEqual(
            size_receipt["rejection_reason"],
            "logical_bytes_estimate_exceeds_configured_ceiling",
        )
        self.assertFalse(size_receipt["ok"])

        destination = Path(self.temporary.name) / "idempotent"
        first = self.fixture.manager.create(
            destination, operation_id="stable-operation", copy_strategy="byte_copy"
        )
        second = self.fixture.manager.create(
            destination, operation_id="stable-operation", copy_strategy="byte_copy"
        )
        self.assertFalse(first["idempotent"])
        self.assertTrue(second["idempotent"])
        self.assertEqual(second["capacity"], first["capacity"])
        self.assertEqual(
            second["legacy_query_audit"], first["legacy_query_audit"]
        )
        with self.assertRaises(FullDataBackupError):
            self.fixture.manager.create(
                destination, operation_id="different-operation", copy_strategy="byte_copy"
            )
        with self.assertRaisesRegex(FullDataBackupError, "same device"):
            self.fixture.manager.create(
                Path(self.temporary.name) / "false-independent",
                operation_id="false-independent",
                storage_intent="independent_storage",
                copy_strategy="byte_copy",
            )

        operation = "stale-operation"
        prefix = ".full-data-stage-%s-" % sha(operation.encode("utf-8"))[:16]
        stale = Path(self.temporary.name) / (prefix + "fixture")
        stale.mkdir()
        (stale / "partial").write_bytes(b"partial")
        with self.assertRaises(FullDataBackupError) as unowned_stale:
            self.fixture.manager.create(
                Path(self.temporary.name) / "stale-cleaned",
                operation_id=operation,
                copy_strategy="byte_copy",
            )
        self.assertEqual(
            unowned_stale.exception.code, "stale_stage_ownership_unproven"
        )
        self.assertEqual((stale / "partial").read_bytes(), b"partial")
        shutil.rmtree(stale)
        cleaned = self.fixture.manager.create(
            Path(self.temporary.name) / "stale-cleaned",
            operation_id=operation,
            copy_strategy="byte_copy",
        )
        self.assertEqual(cleaned["stale_stages_cleaned"], 0)
        self.assertFalse(stale.exists())

        with mock.patch(
            "hapa_language.full_data_backup._shared_capacity_probe",
            return_value={
                "volume_total_bytes": 1000,
                "immediately_free_bytes": 1,
                "important_usage_available_bytes": None,
                "estimated_reclaimable_bytes": None,
                "important_usage_measurement": {
                    "status": "fixture_unavailable",
                    "provider": None,
                },
            },
        ):
            with self.assertRaisesRegex(FullDataBackupError, "reserve") as no_space:
                self.fixture.manager.create(
                    Path(self.temporary.name) / "no-capacity",
                    operation_id="no-capacity",
                    copy_strategy="byte_copy",
                )
        free_receipt = no_space.exception.capacity_receipt
        self.assertIsNotNone(free_receipt)
        self.assertTrue(free_receipt["logical_size_within_ceiling"])
        self.assertFalse(free_receipt["live_free_space_sufficient"])
        self.assertEqual(
            free_receipt["rejection_reason"],
            "measured_live_free_space_would_breach_reserve",
        )
        self.assertFalse((Path(self.temporary.name) / "no-capacity").exists())
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-stage-*no-capacity*")), []
        )

        specs = [{"byte_length": 40, "source_allocated_bytes": 40}]
        with mock.patch(
            "hapa_language.full_data_backup._shared_capacity_probe",
            return_value={
                "volume_total_bytes": 1000,
                "immediately_free_bytes": 10,
                "important_usage_available_bytes": 500,
                "estimated_reclaimable_bytes": 490,
                "important_usage_measurement": {
                    "status": "fixture",
                    "provider": "important-use-fixture",
                },
            },
        ):
            reclaimable = self.fixture.manager._capacity_receipt(
                Path(self.temporary.name),
                specs,
                20,
                clone_eligible=False,
            )
        self.assertTrue(reclaimable["ok"])
        self.assertEqual(
            reclaimable["capacity_basis"],
            "macos_important_usage_with_immediate_reserve",
        )
        self.assertEqual(reclaimable["estimated_reclaimable_bytes"], 490)

    def test_shared_control_blocks_backup_behind_other_operation_type(self):
        huge = 10**15

        def probe(_path):
            return {
                "volume_total_bytes": huge * 3,
                "immediately_free_bytes": huge * 2,
                "important_usage_available_bytes": huge * 2,
                "estimated_reclaimable_bytes": 0,
                "important_usage_measurement": {
                    "status": "fixture",
                    "provider": "test",
                },
            }

        coordinator = CapacityReservationCoordinator(
            self.fixture.manager.capacity_control_root,
            create_registry=True,
            capacity_probe=probe,
        )
        held = coordinator.acquire(
            target_path=self.fixture.state / "wikidict-current-refresh",
            operation_id="held-current-build",
            operation_type="wikidict_current_build",
            build_peak_bytes=huge,
            untouched_reserve_bytes=0,
            idempotency_key="held-current-build",
        )
        destination = Path(self.temporary.name) / "cross-operation-blocked"
        try:
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.create(
                    destination,
                    operation_id="cross-operation-backup",
                    copy_strategy="byte_copy",
                )
            self.assertEqual(blocked.exception.code, "capacity_reservation_denied")
            self.assertFalse(destination.exists())
        finally:
            held.close()

    def test_chunk_hash_and_sqlite_snapshot_progress_can_abort_promptly(self):
        source = Path(self.temporary.name) / "large-source.bin"
        source.write_bytes(b"x" * (3 * 1024 * 1024))
        destination = Path(self.temporary.name) / "large-copy.bin"
        calls = {"count": 0}

        def stop_copy():
            calls["count"] += 1
            if calls["count"] == 3:
                raise FullDataBackupError(
                    "capacity_reserve_breached", "fixture capacity guard"
                )

        with self.assertRaises(FullDataBackupError) as copy_abort:
            FullDataBackupManager._copy_bytes(
                source,
                destination,
                sha(source.read_bytes()),
                source.stat().st_size,
                progress=stop_copy,
            )
        self.assertEqual(copy_abort.exception.code, "capacity_reserve_breached")
        self.assertEqual(calls["count"], 3)

        hash_calls = {"count": 0}

        def stop_hash():
            hash_calls["count"] += 1
            if hash_calls["count"] == 2:
                raise FullDataBackupError(
                    "capacity_reserve_breached", "fixture hash capacity guard"
                )

        with self.assertRaises(FullDataBackupError) as hash_abort:
            _hash_file(source, progress=stop_hash)
        self.assertEqual(hash_abort.exception.code, "capacity_reserve_breached")
        self.assertEqual(hash_calls["count"], 2)

        sqlite_source = Path(self.temporary.name) / "progress.sqlite3"
        connection = sqlite3.connect(sqlite_source)
        try:
            connection.execute("CREATE TABLE payload(value BLOB NOT NULL)")
            connection.execute(
                "INSERT INTO payload(value) VALUES (?)", (b"y" * (2 * 1024 * 1024),)
            )
            connection.commit()
        finally:
            connection.close()
        sqlite_calls = {"count": 0}

        def stop_sqlite():
            sqlite_calls["count"] += 1
            raise FullDataBackupError(
                "capacity_reserve_breached", "fixture SQLite capacity guard"
            )

        with self.assertRaises(FullDataBackupError) as sqlite_abort:
            FullDataBackupManager._snapshot_sqlite_online(
                sqlite_source,
                Path(self.temporary.name) / "progress-copy.sqlite3",
                progress=stop_sqlite,
            )
        self.assertEqual(sqlite_abort.exception.code, "capacity_reserve_breached")
        self.assertGreaterEqual(sqlite_calls["count"], 1)

    def test_private_annotations_are_encrypted_only_and_secret_fields_fail_closed(self):
        private_root = self.fixture.state / "private-annotations"
        private_root.mkdir()
        (private_root / "annotation.json").write_text(
            '{"private":"plaintext"}\n', encoding="utf-8"
        )
        with self.assertRaisesRegex(FullDataBackupError, "encrypted custody"):
            self.fixture.create("plaintext-private")
        (private_root / "annotation.json").unlink()
        ciphertext = b"age-encryption.org/v1\nfixture ciphertext only\n"
        (private_root / "annotation.age").write_bytes(ciphertext)
        created = self.fixture.create("encrypted-private")
        manifest = self.fixture.manager.verify(created["path"])["manifest"]
        self.assertEqual(
            manifest["protection"]["private_annotations"], "encrypted_members_only"
        )
        self.assertTrue(
            any(row["scope"] == "encrypted_private_annotation" for row in manifest["members"])
        )

        (self.fixture.state / "receipts" / "query" / "query.json").write_text(
            '{"schema_version":"fixture","access_token":"FORBIDDEN"}\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(FullDataBackupError, "secret field"):
            self.fixture.create("secret-receipt")

    def test_apfs_clone_truth_fallback_and_offline_guard(self):
        with self.assertRaisesRegex(FullDataBackupError, "offline source"):
            self.fixture.manager.create(
                Path(self.temporary.name) / "clone-online",
                operation_id="clone-online",
                copy_strategy="apfs_clone",
                source_offline=False,
            )
        with mock.patch.object(
            FullDataBackupManager, "_try_apfs_clone", return_value=None
        ):
            fallback = self.fixture.manager.create(
                Path(self.temporary.name) / "clone-fallback",
                operation_id="clone-fallback",
                copy_strategy="auto",
                source_offline=True,
            )
        verified = self.fixture.manager.verify(fallback["path"])
        self.assertTrue(verified["ok"])
        self.assertNotIn("apfs_clone", verified["manifest"]["copy_summary"]["methods"])
        self.assertFalse(
            verified["manifest"]["storage"]["apfs_clone_is_same_device_cow_not_independent"]
        )
        with mock.patch.object(
            FullDataBackupManager, "_try_apfs_clone", return_value=None
        ):
            with self.assertRaisesRegex(FullDataBackupError, "APFS clone"):
                self.fixture.manager.create(
                    Path(self.temporary.name) / "clone-required",
                    operation_id="clone-required",
                    copy_strategy="apfs_clone",
                    source_offline=True,
                )

        cloned = self.fixture.manager.create(
            Path(self.temporary.name) / "clone-actual",
            operation_id="clone-actual",
            copy_strategy="auto",
            source_offline=True,
        )
        clone_verification = self.fixture.manager.verify(cloned["path"])
        self.assertTrue(clone_verification["ok"], clone_verification["errors"])
        clone_methods = clone_verification["manifest"]["copy_summary"]["methods"]
        if sys.platform == "darwin":
            self.assertIn("apfs_clone", clone_methods)
            storage = clone_verification["manifest"]["storage"]
            self.assertTrue(storage["apfs_clone_is_same_device_cow_not_independent"])
            self.assertFalse(storage["independent_storage"])
            shutil.rmtree(self.fixture.state)
            restored = self.fixture.manager.restore(
                cloned["path"], self.fixture.state, offline=True
            )
            self.assertTrue(restored["ok"])

    def test_v2_verification_dispatch_remains_compatible(self):
        legacy_root = Path(self.temporary.name) / "legacy-state"
        legacy_store = Storage(legacy_root)
        legacy = BackupManager(legacy_store)
        legacy_bundle = legacy.create(Path(self.temporary.name) / "legacy-v2")
        dispatcher = FullDataBackupManager(
            legacy_root,
            catalog_paths={
                "wikidict": self.fixture.wikidict_catalog,
                "evidence": self.fixture.evidence_catalog,
            },
            reserve_bytes=0,
        )
        result = dispatcher.verify(legacy_bundle["path"])
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["compatibility_mode"], "legacy_v2")
        with self.assertRaises(FullDataBackupError) as restore_debt:
            dispatcher.restore(legacy_bundle["path"], offline=True)
        self.assertEqual(
            restore_debt.exception.code,
            "legacy_restore_capacity_uncoordinated",
        )

    def test_pre_application_snapshot_v3_remains_truthfully_verifiable(self):
        created = self.fixture.create("legacy-v3-application-gap")
        bundle = Path(created["path"])
        manifest = self.fixture.manager.verify(bundle)["manifest"]
        application_scopes = {
            "private_event_ledger_sqlite_backup_image",
            "public_event_ledger_sqlite_backup_image",
            "card_plane_sqlite_backup_image",
        }
        removed = [
            row for row in manifest["members"] if row["scope"] in application_scopes
        ]
        for row in removed:
            (bundle / "members" / row["path"]).unlink()
        for directory in (
            bundle / "members" / "database",
            bundle / "members" / "card-plane",
        ):
            directory.rmdir()
        manifest["members"] = [
            row for row in manifest["members"] if row["scope"] not in application_scopes
        ]
        scope_summary = {}
        for row in manifest["members"]:
            summary = scope_summary.setdefault(
                row["scope"],
                {"member_count": 0, "logical_bytes": 0, "allocated_bytes": 0},
            )
            summary["member_count"] += 1
            summary["logical_bytes"] += row["byte_length"]
            summary["allocated_bytes"] += row["allocated_bytes"]
        manifest["scope_summary"] = {
            key: scope_summary[key] for key in sorted(scope_summary)
        }
        methods = {}
        for row in manifest["members"]:
            methods[row["copy_method"]] = methods.get(row["copy_method"], 0) + 1
        manifest["copy_summary"] = {
            "methods": {key: methods[key] for key in sorted(methods)},
            "logical_bytes": sum(row["byte_length"] for row in manifest["members"]),
            "allocated_bytes_reported": sum(
                row["allocated_bytes"] for row in manifest["members"]
            ),
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
        }
        manifest["protection"] = {
            "bundle": "owner_selected_local_copy",
            "private_annotations": "not_present",
            "secrets": "excluded_fail_closed",
        }
        capacity_v1_fields = {
            "schema",
            "logical_bytes_estimate",
            "source_allocated_bytes_reported",
            "free_bytes_before",
            "reserve_bytes",
            "working_headroom_bytes",
            "required_free_bytes",
            "accounting_basis",
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership",
        }
        manifest["capacity"] = {
            key: value
            for key, value in manifest["capacity"].items()
            if key in capacity_v1_fields
        }
        manifest["capacity"]["schema"] = "hapa.language.full-data-capacity-receipt.v1"
        manifest["capacity"]["required_free_bytes"] = (
            manifest["capacity"]["reserve_bytes"]
            + manifest["capacity"]["working_headroom_bytes"]
        )
        manifest["capacity"]["free_bytes_before"] = max(
            manifest["capacity"]["free_bytes_before"],
            manifest["capacity"]["required_free_bytes"],
        )
        manifest["capacity"]["accounting_basis"] = (
            "logical_byte_copy_or_sqlite_snapshot"
        )
        encoded = (canonical_json(manifest) + "\n").encode("utf-8")
        (bundle / "manifest.json").write_bytes(encoded)
        (bundle / "manifest.sha256").write_text(
            sha(encoded) + "\n", encoding="ascii"
        )
        verified = self.fixture.manager.verify(bundle)
        self.assertTrue(verified["ok"], verified["errors"])
        self.assertEqual(
            verified["application_recovery_audit"]["status"],
            "legacy_v3_not_included",
        )
        with self.assertRaisesRegex(FullDataBackupError, "predates"):
            self.fixture.manager.create(
                bundle,
                operation_id="legacy-v3-application-gap-operation",
                copy_strategy="byte_copy",
            )

    def test_restore_install_failure_rolls_back_target_and_retains_stage(self):
        created = self.fixture.create("restore-failpoint-source")
        target = Path(self.temporary.name) / "existing-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker.write_bytes(b"preserve exact prior target")
        from hapa_language import full_data_backup as backup_module

        real_move = backup_module._rename_directory_noreplace

        def fail_install(source, destination, **kwargs):
            if ".full-data-restore-stage-" in str(source):
                raise OSError("synthetic install failpoint")
            return real_move(source, destination, **kwargs)

        with mock.patch(
            "hapa_language.full_data_backup._rename_directory_noreplace",
            side_effect=fail_install,
        ):
            with self.assertRaisesRegex(
                OSError, "synthetic install failpoint"
            ) as failed:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(marker.read_bytes(), b"preserve exact prior target")
        stages = list(
            Path(self.temporary.name).glob(".full-data-restore-stage-*")
        )
        self.assertEqual(len(stages), 1)
        self.assertTrue(stages[0].is_dir())
        self.assertEqual(
            failed.exception.cleanup_evidence["status"],
            "retained_manual_cleanup_required",
        )
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-displaced-*")), []
        )

    def test_restore_post_install_audit_failure_restores_displaced_target(self):
        created = self.fixture.create("restore-post-install-failpoint-source")
        target = Path(self.temporary.name) / "post-install-existing-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker.write_bytes(b"preserve prior target through final audits")
        from hapa_language import full_data_backup as backup_module

        real_audit = backup_module._corpus_audit

        def fail_final_audit(path):
            if Path(path) == target / "corpus" / "corpus.sqlite3":
                raise FullDataBackupError(
                    "synthetic_post_install_failure", "fixture final audit failure"
                )
            return real_audit(path)

        with mock.patch(
            "hapa_language.full_data_backup._corpus_audit",
            side_effect=fail_final_audit,
        ):
            with self.assertRaises(FullDataBackupError) as failed:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(failed.exception.code, "synthetic_post_install_failure")
        self.assertEqual(
            marker.read_bytes(), b"preserve prior target through final audits"
        )
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-displaced-*")),
            [],
        )
        retained = list(
            Path(self.temporary.name).glob(
                ".full-data-restore-failed-install-*"
            )
        )
        self.assertEqual(len(retained), 1)
        self.assertTrue(retained[0].is_dir())
        self.assertEqual(
            failed.exception.cleanup_evidence["target_semantics"],
            "original_target_restored",
        )

    def test_restore_capacity_close_failure_restores_displaced_target(self):
        created = self.fixture.create("restore-close-failure-source")
        target = Path(self.temporary.name) / "restore-close-failure-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker.write_bytes(b"preserve original until capacity close")

        class CloseFailsOnceLease:
            def __init__(self):
                self.close_calls = 0

            def start_auto_renew(self):
                return self

            def check(self, *, force=False):
                return {"ok": True, "force": force}

            def close(self):
                self.close_calls += 1
                if self.close_calls == 1:
                    raise CapacityReservationError(
                        "capacity_ledger_write_failed", "fixture close failure"
                    )
                return {"ok": True, "status": "released"}

        lease = CloseFailsOnceLease()
        with mock.patch(
            "hapa_language.full_data_backup.CapacityReservationCoordinator"
        ) as coordinator_type:
            coordinator_type.return_value.acquire.return_value = lease
            with self.assertRaises(CapacityReservationError) as failed:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
        self.assertEqual(
            marker.read_bytes(), b"preserve original until capacity close"
        )
        self.assertEqual(lease.close_calls, 2)
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-displaced-*")),
            [],
        )
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-stage-*")), []
        )

    def test_restore_committed_marker_write_failure_retains_rollback_debt(self):
        created = self.fixture.create("restore-commit-marker-failure-source")
        target = Path(self.temporary.name) / "restore-commit-marker-failure-target"
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes(b"old target survives failed commit marker")
        from hapa_language import full_data_backup as backup_module

        real_write = backup_module._write_json_control

        def fail_committed(path, value, *, replace_identity=None):
            if value.get("state") == "committed":
                raise FullDataBackupError(
                    "fixture_commit_marker_failed",
                    "fixture committed marker publication failure",
                )
            return real_write(
                path, value, replace_identity=replace_identity
            )

        with mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=fail_committed,
        ):
            with self.assertRaises(FullDataBackupError) as failed:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(failed.exception.code, "fixture_commit_marker_failed")
        self.assertEqual(
            original.read_bytes(), b"old target survives failed commit marker"
        )
        parent = target.parent
        self.assertEqual(
            list(parent.glob(".full-data-restore-displaced-*")), []
        )
        self.assertEqual(len(list(parent.glob(".full-data-restore-debt-*"))), 1)
        self.assertEqual(
            len(list(parent.glob(".full-data-restore-failed-install-*"))), 1
        )
        self.assertEqual(
            failed.exception.cleanup_evidence["target_semantics"],
            "original_target_restored",
        )
        with self.assertRaises(FullDataBackupError) as gated:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            gated.exception.code, "restore_failure_rolled_back_retained"
        )

    def test_restore_recovers_prepared_marker_before_displacement(self):
        created = self.fixture.create("restore-prepared-recovery-source")
        target = Path(self.temporary.name) / "restore-prepared-recovery-target"
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes(b"prepared marker original")
        details = target.lstat()
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="prepared",
            displaced_identity=(int(details.st_dev), int(details.st_ino)),
        )

        with self.assertRaises(FullDataBackupError) as recovered:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            recovered.exception.code, "restore_interrupted_prepared_recovered"
        )
        self.assertEqual(original.read_bytes(), b"prepared marker original")
        self.assertFalse(displaced.exists())
        self.assertTrue(marker.exists())
        self.assertFalse(rollback.exists())
        self.assertFalse(recovered.exception.cleanup_evidence["retry_permitted"])
        with self.assertRaises(FullDataBackupError) as gated:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            gated.exception.code, "restore_interrupted_prepared_recovered"
        )

    def test_restore_rolls_back_installed_uncommitted_marker(self):
        created = self.fixture.create("restore-installed-recovery-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-installed-recovery-target"
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes(b"installed marker old target")
        old_details = target.lstat()
        old_identity = (int(old_details.st_dev), int(old_details.st_ino))

        installed_source = parent / "restore-installed-recovery-fixture"
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_details = installed_source.lstat()
        installed_identity = (
            int(installed_details.st_dev),
            int(installed_details.st_ino),
        )
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(target), str(displaced))
        os.replace(str(installed_source), str(target))

        with self.assertRaises(FullDataBackupError) as recovered:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            recovered.exception.code,
            "restore_interrupted_install_rolled_back",
        )
        self.assertEqual(original.read_bytes(), b"installed marker old target")
        self.assertFalse(displaced.exists())
        self.assertTrue(marker.exists())
        self.assertTrue(rollback.exists())
        self.assertFalse(recovered.exception.cleanup_evidence["retry_permitted"])
        with self.assertRaises(FullDataBackupError) as gated:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            gated.exception.code, "restore_interrupted_install_rolled_back"
        )

    def test_restore_installed_recovery_content_drift_has_custody_evidence(self):
        created = self.fixture.create("restore-installed-drift-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-installed-drift-target"
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes(b"installed drift old target")
        old_details = target.lstat()
        old_identity = (int(old_details.st_dev), int(old_details.st_ino))

        installed_source = parent / "restore-installed-drift-fixture"
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_details = installed_source.lstat()
        installed_identity = (
            int(installed_details.st_dev),
            int(installed_details.st_ino),
        )
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(target), str(displaced))
        os.replace(str(installed_source), str(target))
        real_matches = self.fixture.manager._restored_target_matches

        def drift_quarantine(path, members):
            candidate = Path(path)
            if candidate == rollback:
                (candidate / "post-move-drift").write_bytes(
                    b"quarantine changed after the first verification"
                )
            return real_matches(candidate, members)

        with mock.patch.object(
            self.fixture.manager,
            "_restored_target_matches",
            side_effect=drift_quarantine,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertEqual(
            blocked.exception.code,
            "restore_uncommitted_install_content_drift",
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertEqual(
            evidence["target_semantics"],
            "original_target_restored_uncommitted_install_content_unverified",
        )
        self.assertFalse(evidence["identity_bound"])
        self.assertTrue(evidence["target"]["canonical_binding"])
        self.assertEqual(original.read_bytes(), b"installed drift old target")
        self.assertTrue(marker.exists())
        self.assertTrue(rollback.exists())
        retained = evidence["retained_trees"][0]
        self.assertEqual(retained["path"], str(rollback))
        self.assertTrue(retained["canonical_binding"])
        self.assertEqual(
            retained["transition_cause_code"],
            "restore_uncommitted_install_content_drift",
        )

    def test_installed_recovery_target_recheck_drift_has_custody_evidence(self):
        from hapa_language import full_data_backup as backup_module

        state = self._prepare_installed_recovery_halfway(
            "installed-target-recheck-drift"
        )
        target = state["target"]
        rollback = state["rollback"]
        survivor = target.parent / "installed-target-recheck-survivor"
        real_require = backup_module._require_path_identity
        raced = {"value": False}

        def swap_on_recheck(path, expected_identity, *, kind, code):
            if (
                not raced["value"]
                and Path(path) == target
                and code == "restore_recovered_target_identity_drift"
            ):
                raced["value"] = True
                os.replace(str(target), str(survivor))
                target.mkdir()
                (target / "unrelated").write_bytes(b"target replacement")
            return real_require(
                path,
                expected_identity,
                kind=kind,
                code=code,
            )

        with mock.patch(
            "hapa_language.full_data_backup._require_path_identity",
            side_effect=swap_on_recheck,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    state["created"]["path"],
                    target,
                    offline=True,
                    replace=True,
                )

        self.assertTrue(raced["value"])
        self.assertEqual(
            blocked.exception.code, "restore_recovered_target_identity_drift"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertEqual(
            evidence["target_semantics"],
            "original_target_restoration_identity_drift",
        )
        self.assertFalse(evidence["identity_bound"])
        self.assertIsNone(evidence["target"]["path"])
        self.assertFalse(evidence["target"]["canonical_binding"])
        self.assertEqual(
            (survivor / "owner-marker").read_bytes(),
            b"installed-target-recheck-drift old target",
        )
        retained = evidence["retained_trees"][0]
        self.assertEqual(retained["path"], str(rollback))
        self.assertTrue(retained["canonical_binding"])
        self.assertTrue(state["marker"].exists())

    def test_installed_recovery_retained_record_drift_has_custody_evidence(self):
        from hapa_language import full_data_backup as backup_module

        state = self._prepare_installed_recovery_halfway(
            "installed-retained-record-drift"
        )
        target = state["target"]
        rollback = state["rollback"]
        survivor = target.parent / "installed-retained-record-survivor"
        real_record = backup_module._retained_tree_identity_receipt
        raced = {"value": False}

        def swap_before_record(path, *, expected_identity, role):
            if not raced["value"] and Path(path) == rollback:
                raced["value"] = True
                os.replace(str(rollback), str(survivor))
                rollback.mkdir()
                (rollback / "unrelated").write_bytes(
                    b"quarantine replacement"
                )
            return real_record(
                path,
                expected_identity=expected_identity,
                role=role,
            )

        with mock.patch(
            "hapa_language.full_data_backup._retained_tree_identity_receipt",
            side_effect=swap_before_record,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    state["created"]["path"],
                    target,
                    offline=True,
                    replace=True,
                )

        self.assertTrue(raced["value"])
        self.assertEqual(
            blocked.exception.code, "restore_retained_tree_identity_drift"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertEqual(
            evidence["target_semantics"],
            (
                "original_target_restored_uncommitted_install_"
                "identity_or_measurement_drift"
            ),
        )
        self.assertFalse(evidence["identity_bound"])
        self.assertTrue(evidence["target"]["canonical_binding"])
        retained = evidence["retained_trees"][0]
        self.assertIsNone(retained["path"])
        self.assertFalse(retained["canonical_binding"])
        self.assertEqual(
            retained["measurement_error"],
            "restore_cleanup_debt_identity_drift",
        )
        self.assertEqual(
            (rollback / "unrelated").read_bytes(),
            b"quarantine replacement",
        )
        verification = self.fixture.manager.verify(state["created"]["path"])
        self.assertTrue(
            self.fixture.manager._restored_target_matches(
                survivor, verification["manifest"]["members"]
            )
        )
        self.assertTrue(state["marker"].exists())

    def test_restore_prepared_marker_preserves_target_replacement(self):
        created = self.fixture.create("restore-prepared-replacement-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-prepared-replacement-target"
        target.mkdir()
        (target / "original").write_bytes(b"bound original")
        details = target.lstat()
        _displaced, marker, _rollback = self._write_restore_marker(
            created,
            target,
            state="prepared",
            displaced_identity=(int(details.st_dev), int(details.st_ino)),
        )
        survivor = parent / "prepared-attempt-owned-original"
        os.replace(str(target), str(survivor))
        target.mkdir()
        replacement = target / "replacement"
        replacement.write_bytes(b"never remove replacement")

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            blocked.exception.code, "restore_prepared_target_identity_drift"
        )
        self.assertEqual(replacement.read_bytes(), b"never remove replacement")
        self.assertEqual(
            (survivor / "original").read_bytes(), b"bound original"
        )
        self.assertTrue(marker.exists())

    def test_restore_rejects_tampered_state_marker_without_mutation(self):
        created = self.fixture.create("restore-marker-tamper-source")
        target = Path(self.temporary.name) / "restore-marker-tamper-target"
        target.mkdir()
        original = target / "owner-marker"
        original.write_bytes(b"preserve beneath tampered marker")
        details = target.lstat()
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="prepared",
            displaced_identity=(int(details.st_dev), int(details.st_ino)),
        )
        value = json.loads(marker.read_text(encoding="utf-8"))
        value["state"] = "committed"
        marker.write_text(canonical_json(value) + "\n", encoding="utf-8")
        marker_details = marker.lstat()
        marker_identity = [
            int(marker_details.st_dev),
            int(marker_details.st_ino),
        ]

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            blocked.exception.code, "restore_cleanup_debt_marker_invalid"
        )
        self.assertEqual(
            original.read_bytes(), b"preserve beneath tampered marker"
        )
        self.assertFalse(displaced.exists())
        self.assertFalse(rollback.exists())
        self.assertTrue(marker.exists())
        evidence = blocked.exception.cleanup_evidence
        self.assertEqual(
            evidence["target_semantics"],
            "restore_marker_unverified_state_unknown",
        )
        self.assertFalse(evidence["identity_bound"])
        self.assertFalse(evidence["retry_permitted"])
        self.assertIsNone(evidence["marker_path"])
        receipt = evidence["retained_marker"]
        self.assertIsNone(receipt["path"])
        self.assertEqual(receipt["canonical_path"], str(marker))
        self.assertFalse(receipt["canonical_binding"])
        self.assertEqual(
            [receipt["device"], receipt["inode"]], marker_identity
        )
        self.assertEqual(
            receipt["observed_canonical_identity"], marker_identity
        )
        self.assertIsNone(receipt["byte_length"])
        self.assertGreater(receipt["observed_canonical_byte_length"], 0)

    def test_restore_readable_marker_validation_exit_matrix(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-readable-marker-matrix-source")
        parent = Path(self.temporary.name)
        cases = (
            (
                "invalid-state-type-v3",
                backup_module.RESTORE_DEBT_SCHEMA_V3,
                [],
                True,
                True,
            ),
            (
                "invalid-digest-v3",
                backup_module.RESTORE_DEBT_SCHEMA_V3,
                "prepared",
                False,
                True,
            ),
            (
                "missing-installed-identity-v3",
                backup_module.RESTORE_DEBT_SCHEMA_V3,
                "committed",
                True,
                False,
            ),
            (
                "missing-installed-identity-v2",
                backup_module.RESTORE_DEBT_SCHEMA_V2,
                "committed_no_rollback",
                True,
                True,
            ),
            (
                "unsupported-terminal-v1",
                backup_module.RESTORE_DEBT_SCHEMA_V1,
                "stage_failure_retained",
                True,
                True,
            ),
        )

        for label, schema, state, digest_valid, displaced_bound in cases:
            with self.subTest(label=label):
                target = parent / ("restore-readable-marker-" + label)
                target.mkdir()
                sentinel = target / "sentinel"
                sentinel.write_bytes(label.encode("utf-8"))
                details = target.lstat()
                displaced_identity = (
                    (int(details.st_dev), int(details.st_ino))
                    if displaced_bound
                    else None
                )
                _displaced, marker, _rollback = (
                    self._write_restore_marker_value(
                        created,
                        target,
                        schema=schema,
                        state=state,
                        displaced_identity=displaced_identity,
                        valid_marker_digest=digest_valid,
                    )
                )

                with self.assertRaises(FullDataBackupError) as blocked:
                    self.fixture.manager.restore(
                        created["path"], target, offline=True, replace=True
                    )

                self.assertEqual(
                    blocked.exception.code,
                    "restore_cleanup_debt_marker_invalid",
                )
                evidence = blocked.exception.cleanup_evidence
                self.assertFalse(evidence["identity_bound"])
                self.assertFalse(evidence["retry_permitted"])
                self.assertIsNone(evidence["target"]["path"])
                self.assertFalse(evidence["target"]["canonical_binding"])
                self.assertEqual(evidence["target"]["observed_kind"], "directory")
                self.assertIsNone(evidence["retained_marker"]["path"])
                self.assertFalse(
                    evidence["retained_marker"]["canonical_binding"]
                )
                self.assertEqual(
                    evidence["retained_marker"]["canonical_path"],
                    str(marker),
                )
                self.assertEqual(sentinel.read_bytes(), label.encode("utf-8"))

    def test_restore_v1_v2_v3_prepared_recovery_outputs_bind_target(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-prepared-schema-matrix-source")
        parent = Path(self.temporary.name)
        for label, schema in (
            ("v1", backup_module.RESTORE_DEBT_SCHEMA_V1),
            ("v2", backup_module.RESTORE_DEBT_SCHEMA_V2),
            ("v3", backup_module.RESTORE_DEBT_SCHEMA_V3),
        ):
            with self.subTest(schema=label):
                target = parent / ("restore-prepared-schema-" + label)
                target.mkdir()
                sentinel = target / "sentinel"
                sentinel.write_bytes((label + " target").encode("utf-8"))
                details = target.lstat()
                identity = (int(details.st_dev), int(details.st_ino))
                _displaced, marker, _rollback = (
                    self._write_restore_marker_value(
                        created,
                        target,
                        schema=schema,
                        state="prepared",
                        displaced_identity=identity,
                    )
                )

                with self.assertRaises(FullDataBackupError) as recovered:
                    self.fixture.manager.restore(
                        created["path"], target, offline=True, replace=True
                    )

                self.assertEqual(
                    recovered.exception.code,
                    "restore_interrupted_prepared_recovered",
                )
                evidence = recovered.exception.cleanup_evidence
                self.assertTrue(evidence["identity_bound"])
                self.assertEqual(evidence["target"]["path"], str(target))
                self.assertTrue(evidence["target"]["canonical_binding"])
                self.assertTrue(
                    evidence["retained_marker"]["canonical_binding"]
                )
                self.assertEqual(
                    sentinel.read_bytes(), (label + " target").encode("utf-8")
                )
                latest, _identity = backup_module._read_json_control(marker)
                self.assertEqual(
                    latest["state"], "prepared_recovered_retained"
                )

    def test_restore_replace_false_with_marker_returns_bound_no_action_receipt(self):
        created = self.fixture.create("restore-replace-false-marker-source")
        target = Path(self.temporary.name) / "restore-replace-false-marker-target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_bytes(b"target stays unchanged")
        details = target.lstat()
        identity = (int(details.st_dev), int(details.st_ino))
        _displaced, marker, _rollback = self._write_restore_marker(
            created,
            target,
            state="prepared",
            displaced_identity=identity,
        )

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=False
            )

        self.assertEqual(blocked.exception.code, "restore_target_exists")
        evidence = blocked.exception.cleanup_evidence
        self.assertTrue(evidence["identity_bound"])
        self.assertEqual(evidence["target"]["path"], str(target))
        self.assertTrue(evidence["target"]["canonical_binding"])
        self.assertEqual(evidence["retained_trees"], [])
        self.assertEqual(evidence["retained_marker"]["path"], str(marker))
        self.assertEqual(sentinel.read_bytes(), b"target stays unchanged")

    def test_restore_visible_marker_without_returned_identity_is_untrusted(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-visible-marker-source")
        target = Path(self.temporary.name) / "restore-visible-marker-target"
        real_write = backup_module._write_json_control

        def fail_stage_copy(*_args, **_kwargs):
            raise FullDataBackupError("fixture_stage_failure", "fixture stage")

        def publish_then_fail(path, value, *, replace_identity=None):
            identity = real_write(
                path, value, replace_identity=replace_identity
            )
            if value.get("state") == "stage_failure_retained":
                raise FullDataBackupError(
                    "fixture_marker_return_failure", "fixture marker return"
                )
            return identity

        with mock.patch.object(
            self.fixture.manager,
            "_copy_verified_member",
            side_effect=fail_stage_copy,
        ), mock.patch(
            "hapa_language.full_data_backup._write_json_control",
            side_effect=publish_then_fail,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True
                )

        self.assertEqual(
            blocked.exception.code, "restore_failure_cleanup_failed"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertIsNone(evidence["target"]["path"])
        marker = Path(evidence["marker_canonical_path"])
        self.assertTrue(marker.exists())
        receipt = evidence["retained_marker"]
        self.assertIsNone(receipt["path"])
        self.assertFalse(receipt["canonical_binding"])
        self.assertEqual(receipt["canonical_path"], str(marker))
        self.assertIsNotNone(receipt["observed_canonical_identity"])

    def test_restore_marker_read_oserrors_return_untrusted_custody(self):
        from hapa_language import full_data_backup as backup_module

        created = self.fixture.create("restore-marker-read-io-source")
        target = Path(self.temporary.name) / "restore-marker-read-io-target"
        target.mkdir()
        (target / "old").write_bytes(b"target remains unchanged")
        target_details = target.lstat()
        _displaced, marker, _rollback = self._write_restore_marker(
            created,
            target,
            state="prepared",
            displaced_identity=(
                int(target_details.st_dev),
                int(target_details.st_ino),
            ),
        )
        marker_details = marker.lstat()
        marker_identity = (
            int(marker_details.st_dev),
            int(marker_details.st_ino),
        )
        real_open = backup_module.os.open
        real_read = backup_module.os.read
        real_flock = backup_module.fcntl.flock

        def fail_marker_open(path, flags, mode=0o777):
            if Path(path) == marker:
                raise OSError(backup_module.errno.EIO, "fixture marker open")
            return real_open(path, flags, mode)

        def fail_marker_read(descriptor, byte_count):
            details = backup_module.os.fstat(descriptor)
            if (int(details.st_dev), int(details.st_ino)) == marker_identity:
                raise OSError(backup_module.errno.EIO, "fixture marker read")
            return real_read(descriptor, byte_count)

        def fail_marker_lock(descriptor, operation):
            if operation == backup_module.fcntl.LOCK_SH:
                raise OSError(backup_module.errno.EIO, "fixture marker lock")
            return real_flock(descriptor, operation)

        failures = {
            "open": mock.patch(
                "hapa_language.full_data_backup.os.open",
                side_effect=fail_marker_open,
            ),
            "read": mock.patch(
                "hapa_language.full_data_backup.os.read",
                side_effect=fail_marker_read,
            ),
            "flock": mock.patch(
                "hapa_language.full_data_backup.fcntl.flock",
                side_effect=fail_marker_lock,
            ),
        }
        for route, patcher in failures.items():
            with self.subTest(route=route), patcher:
                with self.assertRaises(FullDataBackupError) as blocked:
                    self.fixture.manager.restore(
                        created["path"], target, offline=True, replace=True
                    )

                self.assertEqual(
                    blocked.exception.code, "operation_marker_read_failed"
                )
                evidence = blocked.exception.cleanup_evidence
                self.assertFalse(evidence["identity_bound"])
                self.assertFalse(evidence["retry_permitted"])
                self.assertIsNone(evidence["target"]["path"])
                self.assertEqual(
                    evidence["target"]["observed_identity"],
                    [int(target_details.st_dev), int(target_details.st_ino)],
                )
                receipt = evidence["retained_marker"]
                self.assertIsNone(receipt["path"])
                self.assertFalse(receipt["canonical_binding"])
                self.assertEqual(
                    receipt["observed_canonical_identity"],
                    list(marker_identity),
                )
                self.assertEqual(
                    (target / "old").read_bytes(), b"target remains unchanged"
                )

    def test_idempotent_restore_rechecks_target_identity_before_return(self):
        created = self.fixture.create("restore-idempotent-recheck-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-idempotent-recheck-target"
        self.fixture.manager.restore(created["path"], target, offline=True)
        survivor = parent / "restore-idempotent-recheck-survivor"
        real_matches = self.fixture.manager._restored_target_matches
        swapped = {"value": False}

        def swap_after_match(path, members):
            result = real_matches(Path(path), members)
            if result and Path(path) == target and not swapped["value"]:
                swapped["value"] = True
                os.replace(str(target), str(survivor))
                target.mkdir()
                (target / "replacement").write_bytes(b"unrelated target")
            return result

        with mock.patch.object(
            self.fixture.manager,
            "_restored_target_matches",
            side_effect=swap_after_match,
        ):
            with self.assertRaises(FullDataBackupError) as blocked:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )

        self.assertTrue(swapped["value"])
        self.assertEqual(
            blocked.exception.code, "restore_idempotent_target_identity_drift"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertIsNone(evidence["target"]["path"])
        self.assertFalse(evidence["target"]["canonical_binding"])
        self.assertTrue(
            real_matches(
                survivor,
                self.fixture.manager.verify(created["path"])["manifest"][
                    "members"
                ],
            )
        )
        self.assertEqual(
            (target / "replacement").read_bytes(), b"unrelated target"
        )

    def test_restore_active_marker_duplicate_names_return_custody_matrix(self):
        created = self.fixture.create("restore-duplicate-name-matrix-source")
        parent = Path(self.temporary.name)

        for state in ("prepared", "displaced"):
            with self.subTest(state=state):
                target = parent / ("restore-duplicate-name-" + state)
                target.mkdir()
                original = target / "original"
                original.write_bytes((state + " original").encode("utf-8"))
                details = target.lstat()
                expected_identity = (
                    int(details.st_dev),
                    int(details.st_ino),
                )
                displaced, marker, rollback = self._write_restore_marker(
                    created,
                    target,
                    state=state,
                    displaced_identity=expected_identity,
                )
                os.replace(str(target), str(displaced))
                target.mkdir()
                replacement = target / "replacement"
                replacement.write_bytes(b"unrelated target name occupant")

                with self.assertRaises(FullDataBackupError) as blocked:
                    self.fixture.manager.restore(
                        created["path"], target, offline=True, replace=True
                    )

                self.assertEqual(
                    blocked.exception.code, "restore_cleanup_debt_conflict"
                )
                evidence = blocked.exception.cleanup_evidence
                self.assertFalse(evidence["identity_bound"])
                self.assertFalse(evidence["retry_permitted"])
                self.assertIsNone(evidence["target"]["path"])
                self.assertFalse(evidence["target"]["canonical_binding"])
                retained = evidence["retained_trees"][0]
                self.assertEqual(retained["path"], str(displaced))
                self.assertTrue(retained["canonical_binding"])
                self.assertTrue(evidence["retained_marker"]["canonical_binding"])
                self.assertEqual(
                    (displaced / "original").read_bytes(),
                    (state + " original").encode("utf-8"),
                )
                self.assertEqual(
                    replacement.read_bytes(), b"unrelated target name occupant"
                )
                self.assertFalse(rollback.exists())

    def test_restore_unsafe_rollback_name_returns_no_action_custody(self):
        created = self.fixture.create("restore-unsafe-rollback-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-unsafe-rollback-target"
        target.mkdir()
        original = target / "old"
        original.write_bytes(b"exact displaced old target")
        old_details = target.lstat()
        old_identity = (int(old_details.st_dev), int(old_details.st_ino))

        installed_source = parent / "restore-unsafe-rollback-installed"
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_details = installed_source.lstat()
        installed_identity = (
            int(installed_details.st_dev),
            int(installed_details.st_ino),
        )
        displaced, marker, rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(target), str(displaced))
        os.replace(str(installed_source), str(target))
        unrelated = parent / "unsafe-rollback-symlink-target"
        unrelated.mkdir()
        sentinel = unrelated / "sentinel"
        sentinel.write_bytes(b"never traverse or remove")
        rollback.symlink_to(unrelated, target_is_directory=True)
        symlink_details = rollback.lstat()

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertEqual(
            blocked.exception.code, "restore_uncommitted_install_unsafe"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertFalse(evidence["retry_permitted"])
        self.assertTrue(evidence["target"]["canonical_binding"])
        receipts = {item["role"]: item for item in evidence["retained_trees"]}
        self.assertTrue(receipts["displaced_target"]["canonical_binding"])
        contested = receipts["uncommitted_install"]
        self.assertIsNone(contested["path"])
        self.assertFalse(contested["canonical_binding"])
        self.assertEqual(contested["observed_kind"], "symlink")
        self.assertEqual(
            contested["observed_canonical_identity"],
            [int(symlink_details.st_dev), int(symlink_details.st_ino)],
        )
        self.assertTrue(evidence["retained_marker"]["canonical_binding"])
        self.assertEqual(
            (displaced / "old").read_bytes(), b"exact displaced old target"
        )
        self.assertEqual(sentinel.read_bytes(), b"never traverse or remove")
        self.assertTrue(rollback.is_symlink())

    def test_restore_unsafe_installed_target_reports_displaced_custody(self):
        created = self.fixture.create("restore-unsafe-installed-target-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-unsafe-installed-target"
        target.mkdir()
        (target / "old").write_bytes(b"exact displaced target")
        old_details = target.lstat()
        old_identity = (int(old_details.st_dev), int(old_details.st_ino))

        installed_source = parent / "restore-unsafe-installed-fixture"
        self.fixture.manager.restore(
            created["path"], installed_source, offline=True
        )
        installed_details = installed_source.lstat()
        installed_identity = (
            int(installed_details.st_dev),
            int(installed_details.st_ino),
        )
        displaced, marker, _rollback = self._write_restore_marker(
            created,
            target,
            state="installed",
            displaced_identity=old_identity,
            installed_identity=installed_identity,
        )
        os.replace(str(target), str(displaced))
        installed_survivor = parent / "unsafe-installed-survivor"
        os.replace(str(installed_source), str(installed_survivor))
        unrelated = parent / "unsafe-installed-symlink-destination"
        unrelated.mkdir()
        target.symlink_to(unrelated, target_is_directory=True)
        symlink_details = target.lstat()

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertEqual(blocked.exception.code, "unsafe_restore_target")
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertEqual(evidence["target"]["observed_kind"], "symlink")
        self.assertEqual(
            evidence["target"]["observed_identity"],
            [int(symlink_details.st_dev), int(symlink_details.st_ino)],
        )
        receipts = {item["role"]: item for item in evidence["retained_trees"]}
        self.assertEqual(
            receipts["displaced_target"]["path"], str(displaced)
        )
        self.assertTrue(
            receipts["displaced_target"]["canonical_binding"]
        )
        self.assertTrue(evidence["retained_marker"]["canonical_binding"])
        self.assertEqual(
            (displaced / "old").read_bytes(), b"exact displaced target"
        )
        self.assertTrue(marker.exists())

    def test_restore_retains_displaced_tree_with_visible_capacity_debt(self):
        created = self.fixture.create("restore-cleanup-debt-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-cleanup-debt-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker_bytes = b"old target retained only as cleanup debt"
        marker.write_bytes(marker_bytes)
        verification = self.fixture.manager.verify(created["path"])
        committed = self.fixture.manager.restore(
            created["path"], target, offline=True, replace=True
        )
        self.assertTrue(committed["ok"])
        self.assertTrue(committed["committed"])
        self.assertFalse(committed["idempotent"])
        self.assertEqual(
            committed["cleanup"]["status"],
            "committed_with_retained_rollback",
        )
        self.assertEqual(
            committed["cleanup"]["code"],
            "restore_displaced_retained_manual_cleanup_required",
        )
        debt_path = Path(committed["cleanup"]["path"])
        self.assertTrue(debt_path.is_dir())
        self.assertEqual(
            (debt_path / "owner-marker").read_bytes(),
            marker_bytes,
        )
        self.assertFalse(marker.exists())
        retained = committed["cleanup"]["retained_tree"]
        self.assertEqual(retained["path"], str(debt_path))
        self.assertGreaterEqual(retained["apparent_bytes"], len(marker_bytes))
        self.assertGreater(retained["allocated_bytes"], 0)
        self.assertFalse(retained["automatic_deletion"])
        self.assertTrue(retained["manual_operator_action_required"])
        self.assertIn("admission_measurement", retained["capacity_accounting"])
        retained_marker = committed["cleanup"]["retained_marker"]
        self.assertEqual(
            retained_marker["path"], committed["cleanup"]["marker_path"]
        )
        self.assertGreater(retained_marker["inode"], 0)
        self.assertFalse(retained_marker["automatic_deletion"])
        self.assertEqual(
            committed["cleanup"]["retry_mode"],
            "idempotent_verification_only",
        )
        from hapa_language import full_data_backup as backup_module

        committed_marker, _identity = backup_module._read_json_control(
            Path(committed["cleanup"]["marker_path"])
        )
        self.assertEqual(
            committed_marker["schema"], backup_module.RESTORE_DEBT_SCHEMA_V3
        )
        self.assertTrue(committed_marker["retry_permitted"])
        self.assertEqual(
            committed_marker["retry_mode"],
            "idempotent_verification_only",
        )
        self.assertTrue(
            self.fixture.manager._restored_target_matches(
                target, verification["manifest"]["members"]
            )
        )
        self.assertEqual(
            len(list(parent.glob(".full-data-restore-displaced-*"))), 1
        )

        with mock.patch(
            "hapa_language.full_data_backup.CapacityReservationCoordinator",
            side_effect=AssertionError("retry must not reserve or reinstall"),
        ):
            retried = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertTrue(retried["ok"])
        self.assertTrue(retried["committed"])
        self.assertTrue(retried["idempotent"])
        self.assertEqual(
            retried["cleanup"]["status"],
            "committed_with_retained_rollback",
        )
        self.assertTrue(debt_path.is_dir())
        self.assertEqual(
            retried["cleanup"]["retained_tree"]["allocated_bytes"],
            retained["allocated_bytes"],
        )
        self.assertEqual(
            list(parent.glob(".full-data-restore-stage-*")), []
        )

        shutil.rmtree(debt_path)
        marker_only = self.fixture.manager.restore(
            created["path"], target, offline=True, replace=True
        )
        self.assertTrue(marker_only["idempotent"])
        self.assertEqual(
            marker_only["cleanup"]["status"],
            "committed_with_retained_marker",
        )
        self.assertEqual(
            marker_only["cleanup"]["code"],
            "restore_commit_marker_retained_manual_cleanup_required",
        )
        self.assertIsNone(marker_only["cleanup"]["retained_tree"])
        marker_receipt = marker_only["cleanup"]["retained_marker"]
        self.assertTrue(marker_receipt["canonical_binding"])
        self.assertEqual(
            marker_receipt["path"], marker_only["cleanup"]["marker_path"]
        )
        self.assertGreater(marker_receipt["byte_length"], 0)
        self.assertFalse(marker_only["cleanup"]["automatic_cleanup"])
        self.assertEqual(
            marker_only["cleanup"]["retry_mode"],
            "idempotent_verification_only",
        )
        marker_only_journal, _identity = backup_module._read_json_control(
            Path(marker_only["cleanup"]["marker_path"])
        )
        self.assertEqual(marker_only_journal["state"], "committed_no_rollback")
        self.assertTrue(marker_only_journal["retry_permitted"])
        self.assertEqual(
            marker_only_journal["retry_mode"],
            "idempotent_verification_only",
        )

        marker_only_retry = self.fixture.manager.restore(
            created["path"], target, offline=True, replace=True
        )
        self.assertEqual(
            marker_only_retry["cleanup"]["status"],
            "committed_with_retained_marker",
        )
        self.assertEqual(
            marker_only_retry["cleanup"]["retained_marker"]["inode"],
            marker_receipt["inode"],
        )

    def test_restore_never_deletes_unmarked_deterministic_collision(self):
        created = self.fixture.create("restore-unmarked-collision-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-unmarked-collision-target"
        installed = self.fixture.manager.restore(
            created["path"], target, offline=True
        )
        self.assertTrue(installed["ok"])
        restore_identity = hashlib.sha256(str(target).encode("utf-8")).hexdigest()
        collision = parent / (
            ".full-data-restore-displaced-" + restore_identity
        )
        collision.mkdir()
        sentinel = collision / "unrelated"
        sentinel.write_bytes(b"never delete unmarked collision")

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            blocked.exception.code, "restore_cleanup_debt_unowned"
        )
        evidence = blocked.exception.cleanup_evidence
        self.assertFalse(evidence["identity_bound"])
        self.assertIsNone(evidence["retained_marker"])
        self.assertIsNone(evidence["target"]["path"])
        retained = evidence["retained_trees"][0]
        self.assertEqual(retained["canonical_path"], str(collision))
        self.assertIsNone(retained["path"])
        self.assertEqual(retained["observed_kind"], "directory")
        self.assertEqual(
            sentinel.read_bytes(), b"never delete unmarked collision"
        )
        self.assertTrue(target.is_dir())

    def test_restore_cleanup_debt_never_deletes_replacement_identity(self):
        created = self.fixture.create("restore-debt-replacement-source")
        parent = Path(self.temporary.name)
        target = parent / "restore-debt-replacement-target"
        target.mkdir()
        (target / "old").write_bytes(b"old target")
        from hapa_language import full_data_backup as backup_module

        real_remove = backup_module._strict_remove_tree

        def fail_displaced(
            path,
            *,
            original=None,
            code="backup_cleanup_failed",
            expected_identity=None,
        ):
            if code == "restore_displaced_cleanup_failed":
                raise FullDataBackupError(
                    "restore_displaced_cleanup_failed",
                    "fixture displaced cleanup failure",
                )
            return real_remove(
                path,
                original=original,
                code=code,
                expected_identity=expected_identity,
            )

        with mock.patch(
            "hapa_language.full_data_backup._strict_remove_tree",
            side_effect=fail_displaced,
        ):
            committed = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        debt = Path(committed["cleanup"]["path"])
        survivor = debt.with_name(debt.name + "-attempt-owned")
        os.replace(str(debt), str(survivor))
        debt.mkdir()
        sentinel = debt / "unrelated"
        sentinel.write_bytes(b"preserve debt replacement")

        with self.assertRaises(FullDataBackupError) as blocked:
            self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )
        self.assertEqual(
            blocked.exception.code, "restore_cleanup_debt_identity_drift"
        )
        self.assertEqual(
            sentinel.read_bytes(), b"preserve debt replacement"
        )
        self.assertTrue(survivor.is_dir())

    def test_restore_cleanup_validation_race_retains_both_trees(self):
        created = self.fixture.create("restore-cleanup-validation-race-source")
        verification = self.fixture.manager.verify(created["path"])
        parent = Path(self.temporary.name)
        target = parent / "restore-cleanup-validation-race-target"
        target.mkdir()
        original = target / "old"
        original.write_bytes(b"operation-owned displaced tree")
        from hapa_language import full_data_backup as backup_module

        survivor = parent / "attempt-owned-displaced-survivor"
        replacement_bytes = b"unrelated concurrent replacement"
        real_receipt = backup_module._retained_tree_storage_receipt
        raced = {"value": False}

        def replace_after_validation(path, *, expected_identity):
            if not raced["value"]:
                raced["value"] = True
                os.replace(str(path), str(survivor))
                path.mkdir()
                (path / "unrelated").write_bytes(replacement_bytes)
            return real_receipt(path, expected_identity=expected_identity)

        with mock.patch(
            "hapa_language.full_data_backup._retained_tree_storage_receipt",
            side_effect=replace_after_validation,
        ):
            committed = self.fixture.manager.restore(
                created["path"], target, offline=True, replace=True
            )

        self.assertTrue(committed["ok"])
        self.assertTrue(committed["committed"])
        self.assertEqual(
            committed["cleanup"]["status"], "committed_with_cleanup_debt"
        )
        self.assertEqual(
            committed["cleanup"]["cause_code"],
            "restore_cleanup_debt_identity_drift",
        )
        self.assertEqual(
            (
                Path(
                    committed["cleanup"]["retained_tree"]["canonical_path"]
                )
                / "unrelated"
            ).read_bytes(),
            replacement_bytes,
        )
        self.assertIsNone(committed["cleanup"]["path"])
        self.assertFalse(
            committed["cleanup"]["retained_tree"]["canonical_binding"]
        )
        self.assertEqual(
            committed["cleanup"]["retained_tree"]["custody"],
            "name_detached_or_replaced_location_unknown",
        )
        self.assertFalse(committed["cleanup"]["automatic_cleanup"])
        self.assertFalse(committed["cleanup"]["retry_permitted"])
        self.assertEqual(
            (survivor / "old").read_bytes(),
            b"operation-owned displaced tree",
        )
        self.assertTrue(
            self.fixture.manager._restored_target_matches(
                target, verification["manifest"]["members"]
            )
        )

    def test_restore_capacity_denial_and_runtime_abort_never_install(self):
        created = self.fixture.create("restore-capacity-source")
        manifest = self.fixture.manager.verify(created["path"])["manifest"]
        logical_bytes = sum(row["byte_length"] for row in manifest["members"])
        target = Path(self.temporary.name) / "capacity-protected-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker.write_bytes(b"preserve prior target")

        with mock.patch(
            "hapa_language.full_data_backup.CapacityReservationCoordinator"
        ) as coordinator_type:
            coordinator_type.return_value.acquire.side_effect = (
                CapacityReservationError(
                    "capacity_reservation_denied", "fixture aggregate denial"
                )
            )
            with self.assertRaises(FullDataBackupError) as denied:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(denied.exception.code, "capacity_reservation_denied")
        self.assertEqual(marker.read_bytes(), b"preserve prior target")
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-stage-*")), []
        )

        class AbortingLease:
            def __init__(self):
                self.checks = 0
                self.closed = False

            def start_auto_renew(self):
                return self

            def check(self, *, force=False):
                self.checks += 1
                if self.checks >= 4:
                    raise CapacityReservationError(
                        "capacity_reserve_breached", "fixture runtime breach"
                    )
                return {"ok": True, "force": force}

            def close(self):
                self.closed = True
                return {"ok": True, "status": "released"}

        lease = AbortingLease()
        with mock.patch(
            "hapa_language.full_data_backup.CapacityReservationCoordinator"
        ) as coordinator_type:
            coordinator_type.return_value.acquire.return_value = lease
            with self.assertRaises(FullDataBackupError) as aborted:
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
            request = coordinator_type.return_value.acquire.call_args.kwargs
        self.assertEqual(aborted.exception.code, "capacity_reserve_breached")
        self.assertEqual(request["operation_type"], "full_data_restore")
        self.assertEqual(request["target_path"], target.parent)
        self.assertEqual(request["build_peak_bytes"], logical_bytes)
        self.assertTrue(lease.closed)
        self.assertEqual(marker.read_bytes(), b"preserve prior target")
        retained_stages = list(
            Path(self.temporary.name).glob(".full-data-restore-stage-*")
        )
        self.assertEqual(len(retained_stages), 1)
        self.assertTrue(retained_stages[0].is_dir())
        self.assertEqual(
            aborted.exception.cleanup_evidence["status"],
            "retained_manual_cleanup_required",
        )
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-displaced-*")), []
        )


if __name__ == "__main__":
    unittest.main()
