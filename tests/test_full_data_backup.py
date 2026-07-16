import hashlib
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.artifacts import ArtifactStore, _record_digest
from hapa_language.backup import BackupManager
from hapa_language.corpus import CorpusStore
from hapa_language.events import canonical_json
from hapa_language.full_data_backup import (
    FULL_DATA_BACKUP_FORMAT,
    FullDataBackupError,
    FullDataBackupManager,
)
from hapa_language.storage import Storage


def sha(value):
    return hashlib.sha256(value).hexdigest()


def sha_json(value):
    return sha(canonical_json(value).encode("utf-8"))


def write_canonical(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")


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
        )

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
            }.issubset(scopes)
        )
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

    def test_capacity_idempotence_stale_cleanup_storage_truth_and_crash_cleanup(self):
        destination = Path(self.temporary.name) / "idempotent"
        first = self.fixture.manager.create(
            destination, operation_id="stable-operation", copy_strategy="byte_copy"
        )
        second = self.fixture.manager.create(
            destination, operation_id="stable-operation", copy_strategy="byte_copy"
        )
        self.assertFalse(first["idempotent"])
        self.assertTrue(second["idempotent"])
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
        cleaned = self.fixture.manager.create(
            Path(self.temporary.name) / "stale-cleaned",
            operation_id=operation,
            copy_strategy="byte_copy",
        )
        self.assertEqual(cleaned["stale_stages_cleaned"], 1)
        self.assertFalse(stale.exists())

        usage = shutil.disk_usage(Path(self.temporary.name))
        low = type(usage)(usage.total, usage.used, 1)
        with mock.patch(
            "hapa_language.full_data_backup.shutil.disk_usage", return_value=low
        ):
            with self.assertRaisesRegex(FullDataBackupError, "reserve"):
                self.fixture.manager.create(
                    Path(self.temporary.name) / "no-capacity",
                    operation_id="no-capacity",
                    copy_strategy="byte_copy",
                )
        self.assertFalse((Path(self.temporary.name) / "no-capacity").exists())
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-stage-*no-capacity*")), []
        )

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

    def test_restore_install_failure_rolls_back_target_and_cleans_stage(self):
        created = self.fixture.create("restore-failpoint-source")
        target = Path(self.temporary.name) / "existing-target"
        target.mkdir()
        marker = target / "owner-marker"
        marker.write_bytes(b"preserve exact prior target")
        real_replace = os.replace

        def fail_install(source, destination):
            if ".full-data-restore-stage-" in str(source):
                raise OSError("synthetic install failpoint")
            return real_replace(source, destination)

        with mock.patch(
            "hapa_language.full_data_backup.os.replace", side_effect=fail_install
        ):
            with self.assertRaisesRegex(OSError, "synthetic install failpoint"):
                self.fixture.manager.restore(
                    created["path"], target, offline=True, replace=True
                )
        self.assertEqual(marker.read_bytes(), b"preserve exact prior target")
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-stage-*")), []
        )
        self.assertEqual(
            list(Path(self.temporary.name).glob(".full-data-restore-displaced-*")), []
        )


if __name__ == "__main__":
    unittest.main()
