import hashlib
import inspect
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.artifacts import ArtifactError
from hapa_language.wikidict_acquisition import (
    AcquisitionError,
    AcquisitionInterrupted,
    WikidictAcquisitionManager,
)


ROOT = Path(__file__).resolve().parents[1]


def git(repo, *arguments):
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@invalid.local",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@invalid.local",
            "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
        },
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))
    return result.stdout.decode("ascii").strip()


def make_repository(root, repository_id, files):
    repo = root / "repositories" / repository_id
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "bounded fixture")
    commit = git(repo, "rev-parse", "HEAD")
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    objects = []
    for name, content in files.items():
        role = "license" if name == "LICENSE" else "readme" if name == "README.md" else "data"
        objects.append(
            {
                "repository_id": repository_id,
                "git_path": name,
                "role": role,
                "git_blob_oid": git(repo, "rev-parse", "HEAD:" + name),
                "expected_sha256": hashlib.sha256(content).hexdigest(),
                "expected_bytes": len(content),
            }
        )
    return {"repository_id": repository_id, "commit_oid": commit, "tree_oid": tree}, objects


def make_fixture(root):
    shared_license = b"CC0 1.0 fixture evidence\n"
    first, first_objects = make_repository(
        root,
        "fixture-it",
        {
            "LICENSE": shared_license,
            "README.md": b"fixture it readme\n",
            "data/en-it_wiki.txt": b"hello\tciao\nworld\tmondo\n",
        },
    )
    second, second_objects = make_repository(
        root,
        "fixture-wordlist",
        {
            "LICENSE": shared_license,
            "README.md": b"fixture wordlist readme\n",
            "data/it-wordlist_wiki.txt": b"ciao\nmondo\n",
        },
    )
    manifest = WikidictAcquisitionManager.build_fixture_manifest(
        "micro-six-language-custody",
        [first, second],
        first_objects + second_objects,
        ["en", "it"],
    )
    (root / "wikidict-fixture.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def tree_fingerprint(root):
    rows = []
    if not root.exists():
        return rows
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            rows.append((relative, "symlink", os.readlink(path)))
        elif path.is_file():
            raw = path.read_bytes()
            rows.append((relative, "file", len(raw), hashlib.sha256(raw).hexdigest()))
        else:
            rows.append((relative, "directory"))
    return rows


class WikidictAcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.work = Path(self.temporary.name)
        self.fixture = self.work / "fixture"
        self.fixture.mkdir()
        self.manifest = make_fixture(self.fixture)
        self.catalog = json.loads((ROOT / "data/wikidict/source-catalog.json").read_text())

    def tearDown(self):
        self.temporary.cleanup()

    def manager(self, name="state", **limits):
        return WikidictAcquisitionManager(
            self.work / name,
            self.catalog,
            fixture_root=self.fixture,
            **limits,
        )

    def test_catalog_plan_closes_37_logical_33_unique_and_groups_license(self):
        with self.manager() as manager:
            plan = manager.catalog_plan()
        self.assertEqual(len(plan["logical_inventory"]), 37)
        self.assertEqual(len(plan["unique_objects"]), 33)
        self.assertTrue(
            all(
                row["source_path"].startswith(row["repository_id"] + "/")
                for row in plan["logical_inventory"]
            )
        )
        shared = [row for row in plan["unique_objects"] if len(row["source_paths"]) == 5]
        self.assertEqual(len(shared), 1)
        self.assertTrue(all(path.endswith("/LICENSE") for path in shared[0]["source_paths"]))
        self.assertEqual(plan["plan_digest"], hashlib.sha256(
            json.dumps(
                {key: value for key, value in plan.items() if key != "plan_digest"},
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest())

    def test_public_acquisition_api_has_no_url_ref_path_or_archive_mode(self):
        signature = inspect.signature(WikidictAcquisitionManager.acquire_local_fixture)
        self.assertEqual(list(signature.parameters), ["self", "dry_run", "interrupt_after_objects"])
        signature = inspect.signature(
            WikidictAcquisitionManager.acquire_catalog_from_contained_repositories
        )
        self.assertEqual(list(signature.parameters), ["self", "dry_run", "interrupt_after_objects"])
        with self.assertRaises(AcquisitionError):
            WikidictAcquisitionManager(
                self.work / "ssrf-state",
                self.catalog,
                fixture_root="http://169.254.169.254/latest/meta-data",
            )

    def test_managed_network_dry_run_uses_only_catalog_constants_and_does_not_fetch(self):
        with self.manager("network-plan") as manager, mock.patch(
            "hapa_language.wikidict_acquisition.subprocess.run"
        ) as run:
            result = manager.fetch_catalog_sources(dry_run=True)
            acquisition = manager.fetch_and_acquire_catalog(dry_run=True)
        run.assert_not_called()
        self.assertEqual(result["status"], "planned")
        self.assertTrue(result["network_required"])
        self.assertEqual(acquisition["expected"], {
            "logical_artifact_count": 37,
            "unique_blob_count": 33,
        })
        for expected, repository in zip(result["repositories"], self.catalog["repositories"]):
            self.assertEqual(expected["source_uri"], repository["url"])
            self.assertEqual(expected["commit_oid"], repository["commit_oid"])

    def test_dated_dump_identity_comes_only_from_verified_adr_lock(self):
        value = WikidictAcquisitionManager.pinned_dated_dump_spec(
            "itwiki", "page_props"
        )
        self.assertEqual(value["upstream_checksum"], {
            "algorithm": "sha1",
            "value": "fc18de30102ecd18ec395a69e11ebdc7567200ee",
        })
        self.assertEqual(value["expected_bytes"], 61771564)
        self.assertEqual(
            value["source_uri"],
            "https://dumps.wikimedia.org/itwiki/20260701/itwiki-20260701-page_props.sql.gz",
        )
        with self.assertRaises(AcquisitionError):
            WikidictAcquisitionManager.pinned_dated_dump_spec("evilwiki", "page")
        with self.assertRaises(AcquisitionError):
            WikidictAcquisitionManager.pinned_dated_dump_spec("itwiki", "langlinks")

    def test_dry_run_then_acquire_repeat_and_offline_verify_are_idempotent(self):
        with self.manager() as manager:
            before = tree_fingerprint(manager.state_root)
            planned = manager.acquire_local_fixture(dry_run=True)
            self.assertEqual(planned["status"], "planned")
            self.assertFalse(planned["writes_performed"])
            self.assertEqual(list((manager.root / "jobs").iterdir()), [])
            self.assertEqual(tree_fingerprint(manager.state_root), before)
            first = manager.acquire_local_fixture()
            repeat = manager.acquire_local_fixture()
            self.assertEqual(first, repeat)
            self.assertEqual(first["status"], "verified")
            self.assertIsNotNone(first["acquired_at"])
            self.assertEqual(first["snapshot"]["logical_artifact_count"], 6)
            self.assertEqual(first["snapshot"]["unique_blob_count"], 5)
            self.assertEqual(
                len([row for row in first["snapshot"]["inventory"] if row["role"] == "license"]),
                2,
            )
            verified = manager.verify_offline(first["job_id"])
            self.assertTrue(verified["ok"], verified)
            self.assertFalse(verified["network_required"])
            self.assertEqual(list((manager.root / "staging").iterdir()), [])

    def test_resume_is_bounded_and_does_not_touch_event_or_corpus_ledgers(self):
        state = self.work / "resume-state"
        state.mkdir()
        sentinels = {}
        for relative in ("databases/private.sqlite3", "databases/public.sqlite3", "corpus/corpus.sqlite3"):
            path = state / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("sentinel:" + relative).encode())
            sentinels[relative] = path.read_bytes()
        with WikidictAcquisitionManager(state, self.catalog, fixture_root=self.fixture) as manager:
            with self.assertRaises(AcquisitionInterrupted):
                manager.acquire_local_fixture(interrupt_after_objects=2)
            jobs = list((manager.root / "jobs").glob("*.json"))
            self.assertEqual(len(jobs), 1)
            staging = json.loads(jobs[0].read_text())
            self.assertEqual(staging["status"], "staging")
            self.assertEqual(len(staging["observed_objects"]), 2)
            completed = manager.acquire_local_fixture()
            self.assertEqual(completed["status"], "verified")
        for relative, content in sentinels.items():
            self.assertEqual((state / relative).read_bytes(), content)

    def test_snapshot_is_deterministic_while_receipt_time_is_custody_only(self):
        with self.manager("deterministic-a") as first_manager:
            first = first_manager.acquire_local_fixture()
        with self.manager("deterministic-b") as second_manager:
            second = second_manager.acquire_local_fixture()
        self.assertEqual(first["snapshot"], second["snapshot"])
        self.assertNotIn("acquired_at", first["snapshot"])
        self.assertNotIn("job_id", first["snapshot"])

    def test_partial_resume_state_quarantines_instead_of_publishing(self):
        with self.manager("partial") as manager:
            with self.assertRaises(AcquisitionInterrupted):
                manager.acquire_local_fixture(interrupt_after_objects=1)
            staged = next((manager.root / "staging").iterdir())
            content = staged.read_bytes()
            staged.write_bytes(content[:-1])
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "partial_or_size_mismatch")
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_missing_receipted_stage_is_terminal_not_reacquired(self):
        with self.manager("missing-receipted") as manager:
            with self.assertRaises(AcquisitionInterrupted):
                manager.acquire_local_fixture(interrupt_after_objects=1)
            staged = next((manager.root / "staging").iterdir())
            staged.unlink()
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "receipted_stage_missing")
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_checksum_mismatch_quarantines_before_any_vault_publication(self):
        manifest = json.loads((self.fixture / "wikidict-fixture.json").read_text())
        target = next(row for row in manifest["objects"] if row["role"] == "data")
        target["expected_sha256"] = "f" * 64
        unsigned = {key: value for key, value in manifest.items() if key != "manifest_digest"}
        manifest["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(manifest))
        with self.manager("mismatch") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "sha256_or_size_mismatch")
            self.assertEqual(list((manager.artifact_store.root / "raw" / "sha256").rglob("[0-9a-f]" * 64)), [])
            quarantine_path = manager.root / "quarantine" / (receipt["job_id"] + ".json")
            quarantine_bytes = quarantine_path.read_bytes()
            quarantine_path.unlink()
            self.assertEqual(manager.acquire_local_fixture(), receipt)
            self.assertEqual(quarantine_path.read_bytes(), quarantine_bytes)

    def test_duplicate_blob_custody_conflict_rejects_before_staging(self):
        manifest = json.loads((self.fixture / "wikidict-fixture.json").read_text())
        groups = {}
        for row in manifest["objects"]:
            groups.setdefault(row["git_blob_oid"], []).append(row)
        duplicates = next(rows for rows in groups.values() if len(rows) > 1)
        duplicates[1]["expected_sha256"] = "e" * 64
        unsigned = {key: value for key, value in manifest.items() if key != "manifest_digest"}
        manifest["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(manifest))
        with self.manager("duplicate-conflict") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(
                receipt["errors"][0]["code"], "duplicate_blob_custody_conflict"
            )
            self.assertEqual(list((manager.root / "staging").iterdir()), [])
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_unreceipted_partial_stage_restarts_from_zero(self):
        with self.manager("unreceipted-restart") as manager:
            planned = manager.acquire_local_fixture(dry_run=True)
            oid = self.manifest["objects"][0]["git_blob_oid"]
            stale = manager.root / "staging" / (planned["job_id"] + "-" + oid)
            stale.write_bytes(b"partial-crash")
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "verified")
            self.assertTrue(manager.verify_offline(receipt["job_id"])["ok"])
            self.assertEqual(list((manager.root / "staging").iterdir()), [])

    def test_managed_state_directory_replacement_never_writes_outside(self):
        with self.manager("state-replacement") as manager:
            staging = manager.root / "staging"
            pinned = manager.root / "staging-pinned"
            outside = self.work / "outside-staging"
            outside.mkdir()
            staging.rename(pinned)
            os.symlink(outside, staging)
            try:
                with self.assertRaises(AcquisitionError) as caught:
                    manager.acquire_local_fixture()
                self.assertEqual(caught.exception.code, "managed_state_replaced")
                self.assertEqual(list(outside.iterdir()), [])
            finally:
                staging.unlink()
                pinned.rename(staging)

        with self.manager("state-inode-replacement") as manager:
            staging = manager.root / "staging"
            pinned = manager.root / "staging-pinned"
            staging.rename(pinned)
            staging.mkdir()
            try:
                with self.assertRaises(AcquisitionError) as caught:
                    manager.acquire_local_fixture()
                self.assertEqual(caught.exception.code, "managed_state_replaced")
                self.assertEqual(list(staging.iterdir()), [])
            finally:
                staging.rmdir()
                pinned.rename(staging)

    def test_tree_path_must_resolve_to_the_declared_blob(self):
        manifest = json.loads((self.fixture / "wikidict-fixture.json").read_text())
        first = manifest["objects"][0]
        second = manifest["objects"][1]
        for field in ("git_blob_oid", "expected_sha256", "expected_bytes"):
            first[field], second[field] = second[field], first[field]
        unsigned = {key: value for key, value in manifest.items() if key != "manifest_digest"}
        manifest["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(manifest))
        with self.manager("path-binding") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "git_path_object_mismatch")
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_process_start_failure_is_bounded_quarantine_without_stage_leak(self):
        original_popen = subprocess.Popen

        def fail_blob_stream(arguments, *args, **kwargs):
            if "cat-file" in arguments and "blob" in arguments:
                raise OSError("bounded fixture failure")
            return original_popen(arguments, *args, **kwargs)

        with self.manager("popen-failure") as manager, mock.patch(
            "hapa_language.wikidict_acquisition.subprocess.Popen",
            side_effect=fail_blob_stream,
        ):
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "git_process_failed")
            self.assertEqual(list((manager.root / "staging").iterdir()), [])
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_unsafe_local_git_configuration_is_rejected(self):
        repository_id = self.manifest["repositories"][0]["repository_id"]
        config = self.fixture / "repositories" / repository_id / ".git" / "config"
        with config.open("a", encoding="utf-8") as stream:
            stream.write("\n[include]\n\tpath = /tmp/untrusted-git-config\n")
        with self.manager("unsafe-git-config") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "git_config_unsafe")
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_incomplete_closure_and_wrong_tree_reject_without_publication(self):
        manifest = json.loads((self.fixture / "wikidict-fixture.json").read_text())
        manifest["repositories"][0]["tree_oid"] = "0" * 40
        unsigned = {key: value for key, value in manifest.items() if key != "manifest_digest"}
        manifest["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(manifest))
        with self.manager("wrong-tree") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "immutable_object_mismatch")
            self.assertEqual(manager.artifact_store.list_metadata(), [])

    def test_traversal_symlink_fifo_hardlink_archive_and_oversize_fail_closed(self):
        original = json.loads((self.fixture / "wikidict-fixture.json").read_text())
        traversal = json.loads(json.dumps(original))
        traversal["objects"][0]["git_path"] = "../LICENSE"
        unsigned = {key: value for key, value in traversal.items() if key != "manifest_digest"}
        traversal["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(traversal))
        with self.manager("traversal") as manager:
            with self.assertRaises(AcquisitionError) as caught:
                manager.acquire_local_fixture()
            self.assertEqual(caught.exception.code, "unsafe_path")

        controlled = json.loads(json.dumps(original))
        controlled["objects"][0]["git_path"] = "bad\u0000path"
        unsigned = {key: value for key, value in controlled.items() if key != "manifest_digest"}
        controlled["manifest_digest"] = hashlib.sha256(
            json.dumps(unsigned, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(controlled))
        with self.manager("control-character") as manager:
            with self.assertRaises(AcquisitionError) as caught:
                manager.acquire_local_fixture()
            self.assertEqual(caught.exception.code, "unsafe_path")

        (self.fixture / "wikidict-fixture.json").write_text(json.dumps(original))
        repo = self.fixture / "repositories" / original["repositories"][0]["repository_id"]
        moved = repo.with_name(repo.name + "-real")
        repo.rename(moved)
        os.symlink(moved, repo)
        with self.manager("symlink") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertEqual(receipt["errors"][0]["code"], "symlink_rejected")
        repo.unlink()
        moved.rename(repo)

        archive_repo = self.fixture / "repositories" / original["repositories"][1]["repository_id"]
        archive_real = archive_repo.with_name(archive_repo.name + "-real")
        archive_repo.rename(archive_real)
        archive_repo.write_bytes(b"PK\x03\x04" + b"x" * 2048)
        with self.manager("archive") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["errors"][0]["code"], "archive_mode_rejected")
        archive_repo.unlink()
        archive_real.rename(archive_repo)

        fifo_repo = self.fixture / "repositories" / original["repositories"][1]["repository_id"]
        fifo_real = fifo_repo.with_name(fifo_repo.name + "-real")
        fifo_repo.rename(fifo_real)
        os.mkfifo(fifo_repo)
        with self.manager("fifo") as manager:
            receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["errors"][0]["code"], "non_directory_rejected")
        fifo_repo.unlink()
        fifo_real.rename(fifo_repo)

        manifest_path = self.fixture / "wikidict-fixture.json"
        outside = self.work / "manifest-hardlink"
        outside.write_bytes(manifest_path.read_bytes())
        manifest_path.unlink()
        os.link(outside, manifest_path)
        with self.manager("hardlink") as manager:
            with self.assertRaises(AcquisitionError) as caught:
                manager.acquire_local_fixture()
            self.assertEqual(caught.exception.code, "unsafe_state")

        # Restore a safe manifest and prove a configured byte ceiling rejects
        # before Git streaming or artifact publication.
        manifest_path.unlink()
        manifest_path.write_bytes(outside.read_bytes())
        with self.manager("oversize", max_object_bytes=4) as manager:
            with self.assertRaises(AcquisitionError) as caught:
                manager.acquire_local_fixture()
            self.assertEqual(caught.exception.code, "oversize")

    def test_tampered_vault_fails_offline_verification(self):
        with self.manager("tamper") as manager:
            receipt = manager.acquire_local_fixture()
            digest = receipt["snapshot"]["inventory"][0]["sha256"]
            manager.artifact_store.content_path(digest).write_bytes(b"tampered")
            result = manager.verify_offline(receipt["job_id"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "quarantined")
            self.assertIn("vault_artifact_mismatch", result["errors"])

    def test_offline_verification_enforces_exact_semantic_closure(self):
        with self.manager("semantic-closure") as manager:
            receipt = manager.acquire_local_fixture()
            path = manager._job_path(receipt["job_id"])
            tampered = json.loads(path.read_text())
            tampered["source_id"] = "fixture:rewritten"
            tampered["scope"] = "rewritten_scope"
            snapshot = tampered["snapshot"]
            snapshot["schema_version"] = "rewritten.snapshot.schema"
            snapshot["truth_boundary"] = "lexical_equivalence"
            snapshot["languages"] = ["xx"]
            manifest = {
                key: value
                for key, value in snapshot.items()
                if key not in {"manifest_digest", "snapshot_id"}
            }
            snapshot["manifest_digest"] = hashlib.sha256(
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            snapshot["snapshot_id"] = "wikidict-snapshot-" + snapshot["manifest_digest"]
            receipt_basis = {
                key: value for key, value in tampered.items() if key != "receipt_digest"
            }
            tampered["receipt_digest"] = hashlib.sha256(
                json.dumps(
                    receipt_basis,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            path.write_text(
                json.dumps(
                    tampered,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            )
            result = manager.verify_offline(receipt["job_id"])
            self.assertFalse(result["ok"])
            self.assertIn("receipt_snapshot_identity_mismatch", result["errors"])
            self.assertIn("snapshot_schema_mismatch", result["errors"])
            self.assertIn("truth_boundary_mismatch", result["errors"])
            self.assertIn("fixture_manifest_closure_mismatch", result["errors"])

    def test_offline_rejects_self_consistent_unknown_contract_fields(self):
        with self.manager("closed-contract") as manager:
            receipt = manager.acquire_local_fixture()
            path = manager._job_path(receipt["job_id"])
            tampered = json.loads(path.read_text())
            snapshot = tampered["snapshot"]
            snapshot["unknown_snapshot_field"] = {"future": True}
            manifest = {
                key: value
                for key, value in snapshot.items()
                if key not in {"manifest_digest", "snapshot_id"}
            }
            snapshot["manifest_digest"] = hashlib.sha256(
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            snapshot["snapshot_id"] = "wikidict-snapshot-" + snapshot["manifest_digest"]

            for digest in {
                row["sha256"] for row in snapshot["inventory"]
            }:
                metadata_path = manager.artifact_store.metadata_path(digest)
                metadata = json.loads(metadata_path.read_text())
                dataset = metadata["extensions"]["dataset_snapshot"]
                dataset["snapshot_id"] = snapshot["snapshot_id"]
                dataset["manifest_digest"] = snapshot["manifest_digest"]
                metadata_basis = {
                    key: value
                    for key, value in metadata.items()
                    if key != "record_digest"
                }
                metadata["record_digest"] = hashlib.sha256(
                    json.dumps(
                        metadata_basis,
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
                metadata_path.write_text(
                    json.dumps(
                        metadata,
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                    + "\n"
                )

            tampered["unknown_receipt_field"] = "self-consistent"
            receipt_basis = {
                key: value for key, value in tampered.items() if key != "receipt_digest"
            }
            tampered["receipt_digest"] = hashlib.sha256(
                json.dumps(
                    receipt_basis,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            path.write_text(
                json.dumps(
                    tampered,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            )
            result = manager.verify_offline(receipt["job_id"])
            self.assertFalse(result["ok"])
            self.assertIn("receipt_contract_mismatch", result["errors"])
            self.assertIn("snapshot_contract_mismatch", result["errors"])
            self.assertNotIn("snapshot_manifest_digest_mismatch", result["errors"])
            self.assertNotIn("vault_artifact_mismatch", result["errors"])

    def test_nth_vault_failure_never_claims_complete_closure(self):
        with self.manager("nth-vault-failure") as manager:
            original = manager.artifact_store.put_verified_descriptor
            calls = {"count": 0}

            def fail_third(*args, **kwargs):
                calls["count"] += 1
                if calls["count"] == 3:
                    raise ArtifactError("simulated vault member rejection")
                return original(*args, **kwargs)

            with mock.patch.object(
                manager.artifact_store,
                "put_verified_descriptor",
                side_effect=fail_third,
            ):
                receipt = manager.acquire_local_fixture()
            self.assertEqual(receipt["status"], "quarantined")
            self.assertIsNone(receipt["snapshot"])
            self.assertEqual(receipt["errors"][0]["code"], "artifact_vault_rejected")
            candidates = manager.artifact_store.list_metadata()
            self.assertEqual(len(candidates), 2)
            self.assertTrue(
                all(
                    row["extensions"]["dataset_snapshot"]["closure_status"]
                    == "candidate_closure"
                    for row in candidates
                )
            )
            self.assertEqual(
                manager.verify_offline(receipt["job_id"])["status"], "unavailable"
            )

        with self.manager("closure-committed") as manager:
            committed = manager.acquire_local_fixture()
            self.assertEqual(committed["status"], "verified")
            self.assertIsInstance(committed["snapshot"], dict)
            self.assertTrue(manager.verify_offline(committed["job_id"])["ok"])
            self.assertTrue(
                all(
                    row["extensions"]["dataset_snapshot"]["closure_status"]
                    == "candidate_closure"
                    for row in manager.artifact_store.list_metadata()
                )
            )

    def test_verified_retry_removes_stale_stage(self):
        with self.manager("verified-stale-stage") as manager:
            receipt = manager.acquire_local_fixture()
            observed = receipt["observed_objects"][0]
            stale = manager.root / "staging" / (
                receipt["job_id"] + "-" + observed["git_blob_oid"]
            )
            stale.write_bytes(
                manager.artifact_store.read_bytes(observed["observed_sha256"])
            )
            self.assertTrue(stale.exists())
            self.assertEqual(manager.acquire_local_fixture(), receipt)
            self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main()
