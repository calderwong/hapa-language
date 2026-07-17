import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.corpus import CorpusStore
from hapa_language.events import canonical_json
from hapa_language.wikidict_acquisition import WikidictAcquisitionManager
from hapa_language.wikidict_parser import WikidictLegacyImporter
from hapa_language.wikidict_qa import WikidictNamespaceQA
from hapa_language.wikidict_slices import (
    ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
    COVERAGE_TRUTH,
    SLICE_REGISTRY_SCHEMA,
    TARGET_REPOSITORY_UNAVAILABLE,
    TRUTH_BOUNDARY,
    WikidictSliceError,
    WikidictSliceProjector,
    registry_from_catalog,
    validate_slice_registry,
)
from tests.test_wikidict_acquisition import make_repository
from tests.test_wikidict_parser import CATALOG


ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
TARGET_REPOSITORY_LANGUAGES = ("en", "it", "ja", "zh")
SAMPLES = {
    "en": "water",
    "it": "acqua",
    "ja": "水",
    "zh": "水域",
    "vi": "nước",
    "ko": "물",
}


def digest_json(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def object_by_path(objects):
    return {
        row["repository_id"] + "/" + row["git_path"]: row for row in objects
    }


def make_slice_fixture(root, omitted_pairs=(), extra_duplicate_rows=0):
    omitted_pairs = set(omitted_pairs)
    if (
        isinstance(extra_duplicate_rows, bool)
        or not isinstance(extra_duplicate_rows, int)
        or extra_duplicate_rows < 0
    ):
        raise ValueError("extra_duplicate_rows must be a nonnegative integer")
    license_bytes = b"CC0 1.0 fixture evidence\n"
    repositories = []
    objects = []
    repository_targets = {}
    artifact_rows = []
    fixture_contract = {}
    data_by_source_path = {}

    for target in TARGET_REPOSITORY_LANGUAGES:
        repository_id = "fixture-" + target
        files = {
            "LICENSE": license_bytes,
            "README.md": ("fixture %s target repository\n" % target).encode("utf-8"),
        }
        for source in LANGUAGES:
            if source == target:
                continue
            if (source, target) in omitted_pairs:
                continue
            path = "data/%s-%s_wiki.txt" % (source, target)
            target_text = SAMPLES[target]
            if source == "it" and target == "en":
                target_text = "aqua"
            rows = [(SAMPLES[source] + "\t" + target_text + "\n").encode("utf-8")]
            if source == "en" and target == "it":
                rows.extend(
                    (
                        (SAMPLES[source] + "\t" + target_text + "\n").encode("utf-8"),
                        b"Category:Science\tCategoria:Scienza\n",
                        b"broken@@@u0026x\trotto\n",
                        b"conflict\tuno\n",
                        b"conflict\tdue\n",
                    )
                )
                rows.extend(
                    b"water\tacqua\n" for _index in range(extra_duplicate_rows)
                )
            files[path] = b"".join(rows)
            data_by_source_path[repository_id + "/" + path] = files[path]
        repository, repository_objects = make_repository(
            root, repository_id, files
        )
        repositories.append(repository)
        objects.extend(repository_objects)
        repository_targets[repository_id] = target

    wordlist_files = {
        "LICENSE": license_bytes,
        "README.md": b"fixture wordlist repository\n",
        "data/en-wordlist_00_wiki.txt": b"water\nCategory:Science\n",
        "data/en-wordlist_01_wiki.txt": b"hello\n",
        "data/it-wordlist_wiki.txt": "acqua\n".encode("utf-8"),
        "data/ja-wordlist_wiki.txt": "水\n".encode("utf-8"),
        "data/zh-wordlist_wiki.txt": "水域\n".encode("utf-8"),
        "data/vi-wordlist_wiki.txt": "nước\n".encode("utf-8"),
        "data/ko-wordlist_wiki.txt": "물\n".encode("utf-8"),
    }
    wordlist_repo, wordlist_objects = make_repository(
        root, "fixture-wordlist", wordlist_files
    )
    repositories.append(wordlist_repo)
    objects.extend(wordlist_objects)
    repository_targets["fixture-wordlist"] = None
    for name, payload in wordlist_files.items():
        if name not in {"LICENSE", "README.md"}:
            data_by_source_path["fixture-wordlist/" + name] = payload

    objects_by_path = object_by_path(objects)
    repository_records = []
    for repository in repositories:
        repository_id = repository["repository_id"]
        repository_records.append(
            {
                "repository_id": repository_id,
                "commit_oid": repository["commit_oid"],
                "tree_oid": repository["tree_oid"],
                "target_language": repository_targets[repository_id],
                "license_source_path": repository_id + "/LICENSE",
                "license_git_blob_oid": objects_by_path[repository_id + "/LICENSE"][
                    "git_blob_oid"
                ],
                "readme_source_path": repository_id + "/README.md",
                "readme_git_blob_oid": objects_by_path[
                    repository_id + "/README.md"
                ]["git_blob_oid"],
                "metadata": {"fixture": True},
            }
        )

    for target in TARGET_REPOSITORY_LANGUAGES:
        repository_id = "fixture-" + target
        for source in LANGUAGES:
            if source == target:
                continue
            if (source, target) in omitted_pairs:
                continue
            source_path = "%s/data/%s-%s_wiki.txt" % (
                repository_id,
                source,
                target,
            )
            artifact_id = "fixture:pair:%s-%s" % (source, target)
            artifact_rows.append(
                {
                    "artifact_id": artifact_id,
                    "repository_id": repository_id,
                    "source_path": source_path,
                    "expected_git_blob_oid": objects_by_path[source_path][
                        "git_blob_oid"
                    ],
                    "artifact_kind": "directed_title_alignment",
                    "row_format": "pair_tsv",
                    "source_language": source,
                    "target_language": target,
                    "language": None,
                    "segment": None,
                    "semantic_status": "interwiki_title_alignment_only",
                    "owner_language": target,
                }
            )
            fixture_contract[source_path] = {
                "artifact_id": artifact_id,
                "artifact_kind": "directed_title_alignment",
                "source_language": source,
                "target_language": target,
                "language": None,
                "semantic_status": "interwiki_title_alignment_only",
            }

    for language, names in {
        "en": ("data/en-wordlist_00_wiki.txt", "data/en-wordlist_01_wiki.txt"),
        "it": ("data/it-wordlist_wiki.txt",),
        "ja": ("data/ja-wordlist_wiki.txt",),
        "zh": ("data/zh-wordlist_wiki.txt",),
        "vi": ("data/vi-wordlist_wiki.txt",),
        "ko": ("data/ko-wordlist_wiki.txt",),
    }.items():
        for index, name in enumerate(names):
            source_path = "fixture-wordlist/" + name
            artifact_id = (
                "fixture:wordlist:%s:%02d" % (language, index)
                if len(names) > 1
                else "fixture:wordlist:" + language
            )
            artifact_rows.append(
                {
                    "artifact_id": artifact_id,
                    "repository_id": "fixture-wordlist",
                    "source_path": source_path,
                    "expected_git_blob_oid": objects_by_path[source_path][
                        "git_blob_oid"
                    ],
                    "artifact_kind": "monolingual_title_wordlist",
                    "row_format": "wordlist",
                    "source_language": None,
                    "target_language": None,
                    "language": language,
                    "segment": "%02d" % index if len(names) > 1 else None,
                    "semantic_status": "monolingual_title_membership_only",
                    "owner_language": language,
                }
            )
            fixture_contract[source_path] = {
                "artifact_id": artifact_id,
                "artifact_kind": "monolingual_title_wordlist",
                "source_language": None,
                "target_language": None,
                "language": language,
                "semantic_status": "monolingual_title_membership_only",
            }

    artifact_by_pair = {
        (row["source_language"], row["target_language"]): row["artifact_id"]
        for row in artifact_rows
        if row["row_format"] == "pair_tsv"
    }
    directions = []
    for source in LANGUAGES:
        for target in LANGUAGES:
            if source == target:
                continue
            artifact_id = artifact_by_pair.get((source, target))
            debt_code = (
                None
                if artifact_id is not None
                else (
                    ARTIFACT_UNAVAILABLE_IN_PINNED_TREE
                    if target in TARGET_REPOSITORY_LANGUAGES
                    else TARGET_REPOSITORY_UNAVAILABLE
                )
            )
            directions.append(
                {
                    "source_language": source,
                    "target_language": target,
                    "availability_status": (
                        "available"
                        if artifact_id is not None
                        else debt_code
                    ),
                    "artifact_id": artifact_id,
                    "debt_code": debt_code,
                }
            )

    row_counts = {
        path: payload.count(b"\n") for path, payload in data_by_source_path.items()
    }
    pair_artifacts = [row for row in artifact_rows if row["row_format"] == "pair_tsv"]
    wordlist_artifacts = [
        row for row in artifact_rows if row["row_format"] == "wordlist"
    ]
    acceptance_oracle = {
        "oracle_id": "oracle:wikidict:test-core-six",
        "physical_data_file_count": len(artifact_rows),
        "total_byte_length": sum(len(payload) for payload in data_by_source_path.values()),
        "total_physical_rows": sum(row_counts.values()),
        "pair_file_count": len(pair_artifacts),
        "pair_physical_rows": sum(row_counts[row["source_path"]] for row in pair_artifacts),
        "wordlist_file_count": len(wordlist_artifacts),
        "wordlist_physical_rows": sum(
            row_counts[row["source_path"]] for row in wordlist_artifacts
        ),
        "duplicate_rows": (
            0
            if ("en", "it") in omitted_pairs
            else 1 + extra_duplicate_rows
        ),
        "conflict_rows": 0 if ("en", "it") in omitted_pairs else 2,
        "maximum_raw_row_payload_bytes": max(
            len(line)
            for payload in data_by_source_path.values()
            for line in payload[:-1].split(b"\n")
        ),
        "unterminated_rows": 0,
        "owner_physical_rows": [
            {
                "language": language,
                "physical_rows": sum(
                    row_counts[row["source_path"]]
                    for row in artifact_rows
                    if row["owner_language"] == language
                ),
            }
            for language in LANGUAGES
        ],
    }

    manifest = WikidictAcquisitionManager.build_fixture_manifest(
        "six-language-slice-fixture", repositories, objects, LANGUAGES
    )
    (root / "wikidict-fixture.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    registry = validate_slice_registry(
        {
            "schema_version": SLICE_REGISTRY_SCHEMA,
            "registry_id": "registry:wikidict-slices:test-core-six",
            "registry_version": "test.1",
            "source_registry": {
                "schema_version": "hapa.language.wikidict-fixture.v1",
                "catalog_id": CATALOG["catalog_id"],
                "catalog_version": "fixture.1",
                "catalog_sha256": digest_json(manifest),
                "observed_at": "2001-01-01T00:00:00Z",
                "license_identifier": "CC0-1.0",
                "truth_boundary": TRUTH_BOUNDARY,
                "coverage_truth": COVERAGE_TRUTH,
                "staleness": {"status": "bounded_test_fixture"},
            },
            "languages": list(LANGUAGES),
            "repositories": repository_records,
            "artifacts": artifact_rows,
            "directions": directions,
            "acceptance_oracle": acceptance_oracle,
            "limitations": [
                "fixture proves mechanics, not language truth",
                "script, lemma, morphology, tokenization, and sense are not inferred",
            ],
        }
    )
    return registry, fixture_contract


def import_and_qa(fixture_root, state_root, registry, contract, now):
    with mock.patch("hapa_language.wikidict_acquisition.utc_now", return_value=now):
        with WikidictAcquisitionManager(
            state_root,
            CATALOG,
            fixture_root=fixture_root,
            minimum_free_bytes=0,
            max_total_bytes=8 * 1024 * 1024,
            max_object_bytes=2 * 1024 * 1024,
        ) as manager:
            acquisition = manager.acquire_local_fixture()
            corpus = CorpusStore(state_root)
            import_receipt = WikidictLegacyImporter(
                manager, corpus, _test_fixture_contract=contract
            ).import_job(acquisition["job_id"])
    qa_receipt = WikidictNamespaceQA(corpus).run_legacy(
        import_receipt["import_run_id"]
    )
    return corpus, import_receipt, qa_receipt, acquisition


def fake_oid(label):
    return hashlib.sha1(label.encode("utf-8")).hexdigest()


def synthetic_registry(languages, missing_pairs=()):
    missing_pairs = set(missing_pairs)
    repositories = []
    artifacts = []
    for target in languages:
        repository_id = "repo-" + target
        repositories.append(
            {
                "repository_id": repository_id,
                "commit_oid": fake_oid(repository_id + ":commit"),
                "tree_oid": fake_oid(repository_id + ":tree"),
                "target_language": target,
                "license_source_path": repository_id + "/LICENSE",
                "license_git_blob_oid": fake_oid(repository_id + ":license"),
                "readme_source_path": repository_id + "/README.md",
                "readme_git_blob_oid": fake_oid(repository_id + ":readme"),
                "metadata": {},
            }
        )
        for source in languages:
            if source == target:
                continue
            if (source, target) in missing_pairs:
                continue
            artifacts.append(
                {
                    "artifact_id": "artifact:pair:%s-%s" % (source, target),
                    "repository_id": repository_id,
                    "source_path": "%s/data/%s-%s.txt" % (
                        repository_id,
                        source,
                        target,
                    ),
                    "expected_git_blob_oid": fake_oid(
                        "pair:%s-%s" % (source, target)
                    ),
                    "artifact_kind": "directed_title_alignment",
                    "row_format": "pair_tsv",
                    "source_language": source,
                    "target_language": target,
                    "language": None,
                    "segment": None,
                    "semantic_status": "interwiki_title_alignment_only",
                    "owner_language": target,
                }
            )
        artifacts.append(
            {
                "artifact_id": "artifact:wordlist:" + target,
                "repository_id": repository_id,
                "source_path": "%s/data/%s-wordlist.txt" % (
                    repository_id,
                    target,
                ),
                "expected_git_blob_oid": fake_oid("wordlist:" + target),
                "artifact_kind": "monolingual_title_wordlist",
                "row_format": "wordlist",
                "source_language": None,
                "target_language": None,
                "language": target,
                "segment": None,
                "semantic_status": "monolingual_title_membership_only",
                "owner_language": target,
            }
        )
    directions = []
    for source in languages:
        for target in languages:
            if source == target:
                continue
            missing = (source, target) in missing_pairs
            directions.append(
                {
                    "source_language": source,
                    "target_language": target,
                    "availability_status": (
                        ARTIFACT_UNAVAILABLE_IN_PINNED_TREE
                        if missing
                        else "available"
                    ),
                    "artifact_id": (
                        None
                        if missing
                        else "artifact:pair:%s-%s" % (source, target)
                    ),
                    "debt_code": (
                        ARTIFACT_UNAVAILABLE_IN_PINNED_TREE if missing else None
                    ),
                }
            )
    pair_count = sum(row["row_format"] == "pair_tsv" for row in artifacts)
    wordlist_count = len(artifacts) - pair_count
    owner_rows = [
        {
            "language": language,
            "physical_rows": sum(
                row["owner_language"] == language for row in artifacts
            ),
        }
        for language in languages
    ]
    return {
        "schema_version": SLICE_REGISTRY_SCHEMA,
        "registry_id": "registry:synthetic-seven",
        "registry_version": "1",
        "source_registry": {
            "schema_version": "synthetic.v1",
            "catalog_id": "catalog:synthetic-seven",
            "catalog_version": "1",
            "catalog_sha256": "0" * 64,
            "observed_at": "2001-01-01T00:00:00Z",
            "license_identifier": "CC0-1.0",
            "truth_boundary": TRUTH_BOUNDARY,
            "coverage_truth": COVERAGE_TRUTH,
            "staleness": {},
        },
        "languages": list(languages),
        "repositories": repositories,
        "artifacts": artifacts,
        "directions": directions,
        "acceptance_oracle": {
            "oracle_id": "oracle:synthetic-seven",
            "physical_data_file_count": len(artifacts),
            "total_byte_length": len(artifacts),
            "total_physical_rows": len(artifacts),
            "pair_file_count": pair_count,
            "pair_physical_rows": pair_count,
            "wordlist_file_count": wordlist_count,
            "wordlist_physical_rows": wordlist_count,
            "duplicate_rows": 0,
            "conflict_rows": 0,
            "maximum_raw_row_payload_bytes": 1,
            "unterminated_rows": 0,
            "owner_physical_rows": owner_rows,
        },
        "limitations": ["synthetic registry mechanics only"],
    }


class WikidictSliceTests(unittest.TestCase):
    def test_pinned_catalog_translates_to_exact_shared_ownership_topology(self):
        registry = registry_from_catalog(CATALOG)
        self.assertEqual(registry["languages"], list(LANGUAGES))
        self.assertEqual(len(registry["repositories"]), 5)
        self.assertEqual(len(registry["artifacts"]), 27)
        self.assertEqual(len(registry["directions"]), 30)
        self.assertEqual(
            registry["acceptance_oracle"]["total_byte_length"], 579_179_529
        )
        self.assertEqual(
            registry["acceptance_oracle"]["total_physical_rows"], 18_882_228
        )
        self.assertEqual(
            sum(row["availability_status"] == "available" for row in registry["directions"]),
            20,
        )
        owner_counts = {
            language: sum(
                artifact["owner_language"] == language
                for artifact in registry["artifacts"]
            )
            for language in LANGUAGES
        }
        self.assertEqual(
            owner_counts,
            {"en": 7, "it": 6, "ja": 6, "zh": 6, "vi": 1, "ko": 1},
        )
        self.assertTrue(
            all(
                row["debt_code"] == TARGET_REPOSITORY_UNAVAILABLE
                for row in registry["directions"]
                if row["availability_status"] != "available"
            )
        )

    def test_generic_registry_accepts_added_language_without_schema_change(self):
        languages = ("en", "it", "ja", "zh", "vi", "ko", "fr")
        registry = validate_slice_registry(
            synthetic_registry(languages, missing_pairs={("fr", "en")})
        )
        self.assertEqual(registry["languages"], list(languages))
        self.assertEqual(len(registry["directions"]), 42)
        self.assertEqual(len(registry["artifacts"]), 48)
        partial = next(
            row
            for row in registry["directions"]
            if row["source_language"] == "fr" and row["target_language"] == "en"
        )
        self.assertEqual(
            partial["availability_status"],
            ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
        )
        self.assertEqual(
            partial["debt_code"], ARTIFACT_UNAVAILABLE_IN_PINNED_TREE
        )

    def test_partial_tree_debt_survives_sealed_topology_and_offline_fixture(self):
        with tempfile.TemporaryDirectory() as root:
            fixture_root = Path(root) / "fixture"
            fixture_root.mkdir()
            registry, contract = make_slice_fixture(
                fixture_root, omitted_pairs={("ko", "en")}
            )
            corpus, imported, qa, acquisition = import_and_qa(
                fixture_root,
                Path(root) / "state",
                registry,
                contract,
                "2026-07-16T00:00:00.000Z",
            )
            sealed = WikidictSliceProjector(corpus, registry).seal(
                imported["import_run_id"], qa["qa_run_id"], acquisition
            )
            direction = next(
                row
                for row in sealed["stable_content"]["topology"]["directions"]
                if row["source_language"] == "ko"
                and row["target_language"] == "en"
            )
            self.assertEqual(direction["result_status"], "resource_debt")
            self.assertEqual(
                direction["availability_status"],
                ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
            )
            self.assertEqual(
                direction["resource_debt"]["code"],
                ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
            )
            fixture = next(
                row
                for row in sealed["stable_content"]["offline_fixtures"][
                    "directions"
                ]
                if row["source_language"] == "ko"
                and row["target_language"] == "en"
            )
            self.assertEqual(fixture["result_status"], "resource_debt")
            self.assertEqual(
                fixture["expected"]["error_code"],
                ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
            )

    def test_atomic_projection_has_exact_ownership_qa_topology_and_fixtures(self):
        with tempfile.TemporaryDirectory() as root:
            fixture_root = Path(root) / "fixture"
            fixture_root.mkdir()
            registry, contract = make_slice_fixture(fixture_root)
            state = Path(root) / "state"
            corpus, imported, qa, acquisition = import_and_qa(
                fixture_root,
                state,
                registry,
                contract,
                "2026-07-16T00:00:00.000Z",
            )
            connection = corpus.connect()
            try:
                rows_before = connection.execute(
                    "SELECT COUNT(*) FROM source_rows"
                ).fetchone()[0]
            finally:
                connection.close()
            projector = WikidictSliceProjector(corpus, registry)
            sealed = projector.seal(
                imported["import_run_id"], qa["qa_run_id"], acquisition
            )
            self.assertEqual(
                sealed,
                projector.seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                ),
            )
            drifted = copy.deepcopy(registry)
            drifted["artifacts"][0]["expected_git_blob_oid"] = "f" * 40
            with self.assertRaises(WikidictSliceError) as rejected:
                WikidictSliceProjector(corpus, drifted).seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(rejected.exception.code, "acquisition_inventory_mismatch")
            drifted_tree = copy.deepcopy(registry)
            drifted_tree["repositories"][0]["tree_oid"] = "e" * 40
            with self.assertRaises(WikidictSliceError) as rejected_tree:
                WikidictSliceProjector(corpus, drifted_tree).seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(
                rejected_tree.exception.code, "acquisition_repository_mismatch"
            )
            drifted_oracle = copy.deepcopy(registry)
            drifted_oracle["acceptance_oracle"]["total_byte_length"] += 1
            with self.assertRaises(WikidictSliceError) as rejected_oracle:
                WikidictSliceProjector(corpus, drifted_oracle).seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(
                rejected_oracle.exception.code,
                "physical_acceptance_oracle_mismatch",
            )
            skipped_row_oracle = copy.deepcopy(registry)
            skipped_row_oracle["acceptance_oracle"]["total_physical_rows"] += 1
            skipped_row_oracle["acceptance_oracle"]["pair_physical_rows"] += 1
            skipped_row_oracle["acceptance_oracle"]["owner_physical_rows"][0][
                "physical_rows"
            ] += 1
            with self.assertRaises(WikidictSliceError) as rejected_skipped_row:
                WikidictSliceProjector(corpus, skipped_row_oracle).seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(
                rejected_skipped_row.exception.code,
                "physical_acceptance_oracle_mismatch",
            )
            tamper = corpus.connect()
            try:
                source_row = tamper.execute(
                    """
                    SELECT source_row_id FROM source_rows
                    WHERE file_import_id=(
                        SELECT file_import_id FROM file_imports
                        WHERE artifact_id='fixture:wordlist:en:01'
                    ) AND line_number=1
                    """
                ).fetchone()
                self.assertIsNotNone(source_row)
                trigger_sql = tamper.execute(
                    "SELECT sql FROM sqlite_schema WHERE type='trigger' AND name='source_rows_no_update'"
                ).fetchone()[0]
                tamper.execute("DROP TRIGGER source_rows_no_update")
                replacement = b"jello"
                replacement_sha = hashlib.sha256(replacement).hexdigest()
                tamper.execute(
                    """
                    UPDATE source_rows
                    SET raw_row_bytes=?,raw_row_sha256=?,
                        source_text_utf8=?,source_text_sha256=?
                    WHERE source_row_id=?
                    """,
                    (
                        replacement,
                        replacement_sha,
                        replacement,
                        replacement_sha,
                        source_row["source_row_id"],
                    ),
                )
                tamper.execute(trigger_sql)
            finally:
                tamper.close()
            with self.assertRaises(WikidictSliceError) as substituted:
                projector.seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(
                substituted.exception.code, "raw_byte_integrity_mismatch"
            )
            reorder = corpus.connect()
            try:
                trigger_sql = reorder.execute(
                    "SELECT sql FROM sqlite_schema WHERE type='trigger' AND name='source_rows_no_update'"
                ).fetchone()[0]
                reorder.execute("DROP TRIGGER source_rows_no_update")
                original = b"hello"
                original_sha = hashlib.sha256(original).hexdigest()
                reorder.execute(
                    """
                    UPDATE source_rows
                    SET raw_row_bytes=?,raw_row_sha256=?,
                        source_text_utf8=?,source_text_sha256=?,byte_offset=1
                    WHERE source_row_id=?
                    """,
                    (
                        original,
                        original_sha,
                        original,
                        original_sha,
                        source_row["source_row_id"],
                    ),
                )
                reorder.execute(trigger_sql)
            finally:
                reorder.close()
            with self.assertRaises(WikidictSliceError) as reordered:
                projector.seal(
                    imported["import_run_id"], qa["qa_run_id"], acquisition
                )
            self.assertEqual(
                reordered.exception.code, "raw_byte_integrity_mismatch"
            )
            connection = corpus.connect()
            try:
                rows_after = connection.execute(
                    "SELECT COUNT(*) FROM source_rows"
                ).fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(rows_after, rows_before)

            content = sealed["stable_content"]
            self.assertEqual(content["inventory_summary"]["physical_data_file_count"], 27)
            self.assertEqual(content["inventory_summary"]["source_evidence_file_count"], 10)
            self.assertEqual(content["inventory_summary"]["logical_inventory_file_count"], 37)
            self.assertEqual(len(content["physical_data_files"]), 27)
            self.assertEqual(len(content["language_slices"]), 6)
            owner_counts = {
                item["language"]: item["physical_file_count"]
                for item in content["language_slices"]
            }
            self.assertEqual(
                owner_counts,
                {"en": 7, "it": 6, "ja": 6, "zh": 6, "vi": 1, "ko": 1},
            )
            owner_refs = [
                file_id
                for item in content["language_slices"]
                for file_id in item["owned_physical_file_ids"]
            ]
            self.assertEqual(len(owner_refs), 27)
            self.assertEqual(len(set(owner_refs)), 27)
            self.assertEqual(
                content["inventory_summary"]["physical_row_count"], rows_before
            )
            self.assertGreater(content["global_qa_summary"]["duplicate_rows"], 0)
            self.assertGreater(content["global_qa_summary"]["conflict_rows"], 0)
            self.assertGreater(content["global_qa_summary"]["anomaly_rows"], 0)
            self.assertEqual(content["global_qa_summary"]["discovery_eligible_rows"], 0)

            topology = content["topology"]
            self.assertEqual(topology["summary"]["ordered_direction_count"], 30)
            self.assertEqual(topology["summary"]["available_direction_count"], 20)
            self.assertEqual(topology["summary"]["resource_debt_direction_count"], 10)
            self.assertEqual(topology["summary"]["unordered_pair_count"], 15)
            self.assertEqual(topology["summary"]["reciprocal_unordered_pair_count"], 6)
            self.assertEqual(topology["summary"]["one_way_unordered_pair_count"], 8)
            self.assertEqual(topology["summary"]["absent_unordered_pair_count"], 1)
            self.assertTrue(
                all(
                    row["resource_debt"]["code"]
                    == TARGET_REPOSITORY_UNAVAILABLE
                    for row in topology["directions"]
                    if row["result_status"] == "resource_debt"
                )
            )

            fixtures = content["offline_fixtures"]
            self.assertFalse(fixtures["network_required"])
            self.assertFalse(fixtures["adapter_required"])
            self.assertEqual(len(fixtures["exact"]), 6)
            self.assertEqual(len(fixtures["prefix"]), 6)
            self.assertEqual(len(fixtures["directions"]), 30)
            self.assertTrue(
                bytes.fromhex(fixtures["exact"][0]["query_utf8_hex"])
            )
            self.assertEqual(
                content["truth_and_inference_boundary"]["inferred_fields"], []
            )
            self.assertIn(
                "morphology",
                content["truth_and_inference_boundary"]["not_inferred"],
            )
            self.assertEqual(
                sealed["stable_content_sha256"], digest_json(content)
            )
            self.assertEqual(
                sealed["custody_receipt_sha256"], digest_json(sealed["custody"])
            )

    def test_fresh_reacquisition_keeps_content_digest_but_changes_custody(self):
        with tempfile.TemporaryDirectory() as root:
            fixture_root = Path(root) / "fixture"
            fixture_root.mkdir()
            registry, contract = make_slice_fixture(fixture_root)
            first = import_and_qa(
                fixture_root,
                Path(root) / "state-a",
                registry,
                contract,
                "2026-07-16T00:00:00.000Z",
            )
            second = import_and_qa(
                fixture_root,
                Path(root) / "state-b",
                registry,
                contract,
                "2026-07-16T00:00:01.000Z",
            )
            seal_a = WikidictSliceProjector(first[0], registry).seal(
                first[1]["import_run_id"], first[2]["qa_run_id"], first[3]
            )
            seal_b = WikidictSliceProjector(second[0], registry).seal(
                second[1]["import_run_id"], second[2]["qa_run_id"], second[3]
            )
            self.assertNotEqual(first[3]["receipt_digest"], second[3]["receipt_digest"])
            self.assertEqual(
                seal_a["stable_content_sha256"], seal_b["stable_content_sha256"]
            )
            self.assertEqual(
                seal_a["stable_content"]["topology"]["coverage_sha256"],
                seal_b["stable_content"]["topology"]["coverage_sha256"],
            )
            self.assertEqual(
                seal_a["stable_content"]["offline_fixtures"]["fixtures_sha256"],
                seal_b["stable_content"]["offline_fixtures"]["fixtures_sha256"],
            )
            self.assertNotEqual(
                seal_a["custody_receipt_sha256"], seal_b["custody_receipt_sha256"]
            )


if __name__ == "__main__":
    unittest.main()
