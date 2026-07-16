import copy
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hapa_language.gap_discovery import (
    GapDiscoveryEngine,
    GapDiscoveryError,
    validate_gap_candidate,
    validate_gap_classification,
    validate_gap_filter_result,
)
from hapa_language.opportunity_evidence import (
    CORE_LANGUAGES,
    GENERATOR_FAMILY_IDS,
    OpportunityEvidenceError,
    OpportunityEvidenceIndex,
    build_catalog_completion_evidence,
    build_production_readiness_report,
    make_alignment_edge_record,
    make_entity_profile,
    make_fixture_source_binding,
    make_frequency_observation,
    make_dispersion_observation,
    make_lexical_sense_record,
    make_usage_evidence_record,
    validate_alignment_edge_record,
    validate_lexical_sense_record,
    validate_usage_evidence_record,
    validate_frequency_observation,
    validate_dispersion_observation,
)
from hapa_language.opportunity_taxonomy import DIRECTED_LANGUAGE_PAIRS


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "evidence" / "source-catalog.json"
PRODUCTION_AUDIT_PATH = (
    ROOT
    / "docs"
    / "audits"
    / "2026-07-16-opportunity-discovery-production-readiness.json"
)
EXPECTED_CATALOG_DIGEST = "d3c3761fac0407f2cebc51124ecbfb8bc6273e91ff29c6b1233c571538a999b5"

LEXEMES = {
    "en": "blue",
    "it": "blu",
    "ja": "青",
    "zh": "蓝",
    "vi": "xanh",
    "ko": "파랑",
}


class FixtureWorld:
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.index = OpportunityEvidenceIndex(
            self.root / "opportunity-evidence.sqlite3",
            mode="synthetic_fixture",
        )
        self.senses = {}

    def close(self):
        self.temporary.cleanup()

    def make_sense(
        self,
        language,
        key,
        *,
        lemma=None,
        part_of_speech="fixture-pos",
        scope_id="fixture:scope:general",
        multiword_status="single_lexeme",
        morphology_status="unavailable_not_inferred",
        culture_scope="not_applicable",
        register_scope="neutral",
        region_scope="fixture-region",
        community_scope="fixture-community",
        entity_kind="lexical_entry",
        namespace_status="not_applicable",
        numeric_namespace=None,
        artifact_flags=(),
        independence_key=None,
        explicit_variants=(),
    ):
        lemma = lemma or LEXEMES[language]
        independence_key = independence_key or "fixture:lexical:%s" % key
        record = make_lexical_sense_record(
            mode="synthetic_fixture",
            source_native_id="fixture:native:sense:%s" % key,
            sense_version="fixture:v1",
            language=language,
            lemma_text=lemma,
            part_of_speech=part_of_speech,
            definition_text="synthetic definition for %s" % key,
            scope_id=scope_id,
            source_binding=make_fixture_source_binding(
                "fixture:source:lexical:%s" % key,
                "lexical_sense",
                independence_key,
                record_locator="fixture:lexical:%s" % key,
            ),
            entity_profile=make_entity_profile(
                "fixture:entity:sense:%s" % key,
                entity_kind,
                namespace_status=namespace_status,
                numeric_namespace=numeric_namespace,
                artifact_flags=artifact_flags,
            ),
            register_scope=register_scope,
            region_scope=region_scope,
            community_scope=community_scope,
            time_scope="fixture-time",
            multiword_status=multiword_status,
            morphology_status=morphology_status,
            culture_scope=culture_scope,
            semantic_features=["fixture:feature:%s" % key],
            explicit_variants=explicit_variants,
        )
        self.senses[key] = record
        return record

    def ingest_senses(self, *records):
        return self.index.ingest_lexical_senses(records)

    def make_usage(
        self,
        sense,
        key,
        branch="exact_lexeme",
        *,
        register_scope="neutral",
        entity_kind="usage_context",
        namespace_status="not_applicable",
        numeric_namespace=None,
        artifact_flags=(),
        independence_key=None,
        frequency_observation=None,
        dispersion_observation=None,
    ):
        expression = sense["lemma_text"]
        prefix = "fixture context "
        context = prefix + expression + " end"
        independence_key = independence_key or "fixture:usage:%s" % key
        return make_usage_evidence_record(
            mode="synthetic_fixture",
            source_native_id="fixture:native:usage:%s" % key,
            language=sense["language"],
            sense_id=sense["sense_id"],
            expression_text=expression,
            context_text=context,
            match_start=len(prefix),
            match_end=len(prefix) + len(expression),
            usage_branch=branch,
            source_binding=make_fixture_source_binding(
                "fixture:source:usage:%s" % key,
                "monolingual_usage",
                independence_key,
                record_locator="fixture:usage:%s" % key,
            ),
            entity_profile=make_entity_profile(
                "fixture:entity:usage:%s" % key,
                entity_kind,
                namespace_status=namespace_status,
                numeric_namespace=numeric_namespace,
                artifact_flags=artifact_flags,
            ),
            register_scope=register_scope,
            region_scope="fixture-region",
            community_scope="fixture-community",
            time_scope="fixture-time",
            domain_scope="fixture-domain",
            frequency_observation=frequency_observation,
            dispersion_observation=dispersion_observation,
        )

    def make_edge(
        self,
        source_sense,
        target_sense,
        key,
        relationship="exact",
        *,
        support_kind="target_realization",
        entity_kind="lexical_mapping",
        namespace_status="not_applicable",
        numeric_namespace=None,
        artifact_flags=(),
        independence_key=None,
    ):
        independence_key = independence_key or "fixture:alignment:%s" % key
        return make_alignment_edge_record(
            mode="synthetic_fixture",
            source_sense_id=source_sense["sense_id"],
            target_sense_id=target_sense["sense_id"],
            source_language=source_sense["language"],
            target_language=target_sense["language"],
            relationship=relationship,
            scope_id=source_sense["scope_id"],
            support_kind=support_kind,
            source_binding=make_fixture_source_binding(
                "fixture:source:alignment:%s" % key,
                "lexical_sense",
                independence_key,
                record_locator="fixture:alignment:%s" % key,
            ),
            entity_profile=make_entity_profile(
                "fixture:entity:alignment:%s" % key,
                entity_kind,
                namespace_status=namespace_status,
                numeric_namespace=numeric_namespace,
                artifact_flags=artifact_flags,
            ),
        )

    def complete_pair(
        self,
        *,
        source_language="en",
        target_language="it",
        relationship="exact",
        branch="exact_lexeme",
        source_key="source",
        target_key="target",
        target_multiword="single_lexeme",
        target_morphology="unavailable_not_inferred",
        target_culture="not_applicable",
        source_register="neutral",
        target_register="neutral",
        usage_register="neutral",
        lexical_independence="fixture:lexical:pair",
        usage_independence="fixture:usage:pair",
    ):
        source = self.make_sense(
            source_language,
            source_key,
            register_scope=source_register,
        )
        target = self.make_sense(
            target_language,
            target_key,
            multiword_status=target_multiword,
            morphology_status=target_morphology,
            culture_scope=target_culture,
            register_scope=target_register,
            entity_kind=(
                "multiword_expression"
                if target_multiword == "lexicalized_mwe"
                else (
                    "morphological_construction"
                    if target_morphology == "explicit_source_analysis"
                    else "lexical_entry"
                )
            ),
        )
        self.ingest_senses(source, target)
        usage = self.make_usage(
            target,
            "%s-usage" % target_key,
            branch,
            register_scope=usage_register,
            independence_key=usage_independence,
        )
        self.index.ingest_usage_evidence([usage])
        edge = self.make_edge(
            source,
            target,
            "%s-%s" % (source_key, target_key),
            relationship,
            independence_key=lexical_independence,
        )
        self.index.ingest_alignment_edges([edge])
        return source, target, usage, edge


class CatalogCompletionAndProductionTruthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

    def test_catalog_completion_evidence_closes_contract_not_sources(self):
        evidence = build_catalog_completion_evidence(self.catalog)
        self.assertEqual(evidence["catalog_sha256"], EXPECTED_CATALOG_DIGEST)
        self.assertEqual(evidence["language_count"], 6)
        self.assertEqual(evidence["role_count"], 7)
        self.assertEqual(evidence["coverage_cell_count"], 42)
        self.assertEqual(evidence["directed_pair_count"], 30)
        self.assertEqual(evidence["source_count"], 9)
        self.assertEqual(evidence["acquired_source_ids"], ["wikidict-legacy-core-six"])
        self.assertTrue(evidence["wikidict_seed_only"])
        self.assertFalse(evidence["lexical_sources_ready"])
        self.assertFalse(evidence["usage_sources_ready"])
        self.assertFalse(evidence["production_discovery_ready"])
        self.assertEqual(evidence["production_outcome"], "resource_gap")
        self.assertEqual(evidence["candidate_count"], 0)
        self.assertFalse(evidence["accepted_for_teaching"])

    def test_production_readiness_is_exactly_thirty_resource_gaps(self):
        report = build_production_readiness_report(self.catalog)
        self.assertEqual(report["direction_count"], 30)
        self.assertEqual(
            {(row["source_language"], row["target_language"]) for row in report["directions"]},
            set(DIRECTED_LANGUAGE_PAIRS),
        )
        self.assertTrue(all(row["status"] == "resource_gap" for row in report["directions"]))
        self.assertTrue(all(row["route"] == "data_repair" for row in report["directions"]))
        self.assertTrue(all(row["candidate_count"] == 0 for row in report["directions"]))
        self.assertFalse(any(row["lexical_absence_claimed"] for row in report["directions"]))
        self.assertFalse(any(row["inexpressibility_claimed"] for row in report["directions"]))
        self.assertTrue(
            all(
                len(row["generator_families"]) == 8
                and all(
                    family["status"] == "unavailable_resource_gap"
                    and family["model_score"] is None
                    for family in row["generator_families"]
                )
                for row in report["directions"]
            )
        )
        self.assertEqual(report["candidate_count"], 0)
        self.assertFalse(report["network_used"])

    def test_committed_production_audit_matches_runtime_receipt(self):
        report = build_production_readiness_report(self.catalog)
        completion = build_catalog_completion_evidence(self.catalog)
        audit = json.loads(PRODUCTION_AUDIT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(audit["report_sha256"], report["report_sha256"])
        self.assertEqual(
            audit["catalog_completion"]["evidence_sha256"],
            completion["evidence_sha256"],
        )
        self.assertEqual(audit["direction_count"], report["direction_count"])
        self.assertEqual(
            audit["direction_keys"],
            [
                "%s>%s" % (row["source_language"], row["target_language"])
                for row in report["directions"]
            ],
        )
        self.assertEqual(
            [row["family_id"] for row in audit["generator_families"]],
            list(GENERATOR_FAMILY_IDS),
        )
        self.assertTrue(
            all(
                row["status"] == "unavailable_resource_gap"
                and row["model_score"] is None
                for row in audit["generator_families"]
            )
        )
        self.assertEqual(audit["status"], "resource_gap")
        self.assertEqual(audit["candidate_count"], 0)
        self.assertFalse(audit["lexical_absence_claimed"])
        self.assertFalse(audit["inexpressibility_claimed"])
        self.assertFalse(audit["accepted_for_teaching"])
        self.assertFalse(audit["publication_side_effect"])

    def test_production_ensemble_has_no_fabricated_candidates(self):
        with tempfile.TemporaryDirectory() as temporary:
            index = OpportunityEvidenceIndex(
                Path(temporary) / "production.sqlite3",
                mode="production",
                source_catalog=self.catalog,
            )
            run = GapDiscoveryEngine(index).discover_all_directions()
        self.assertEqual(run["direction_count"], 30)
        self.assertEqual(run["resource_gap_direction_count"], 30)
        self.assertEqual(run["candidate_count"], 0)
        self.assertEqual(run["candidates"], [])
        self.assertFalse(run["accepted_for_teaching"])
        self.assertFalse(run["publication_side_effect"])

    def test_wikidict_alignment_seed_cannot_launder_into_lexical_index(self):
        source = self.catalog["sources"][0]
        binding = {
            "schema_version": "hapa.language.evidence-source-binding.v1",
            "source_id": source["source_id"],
            "source_revision": source["version"]["value"],
            "artifact_sha256": source["digest"]["value"],
            "record_locator": "legacy title row fixture locator",
            "independence_key": "wikidict-legacy-core-six",
            "source_role": "lexical_sense",
            "acquisition_status": "acquired_verified",
            "license_plane": source["license_plane"],
            "license_expression": source["license"]["expression"],
            "rights_status": "catalog_closed_single",
            "attribution": "exact pinned source",
            "export_policy": source["license"]["export_policy"],
            "backup_policy": source["license"]["local_backup_policy"],
            "network_used": False,
        }
        with self.assertRaises(OpportunityEvidenceError) as caught:
            make_lexical_sense_record(
                mode="production",
                source_native_id="wikidict:title:1",
                sense_version="v1",
                language="en",
                lemma_text="topic title",
                part_of_speech="unknown",
                definition_text="WikiDict has no lexical definition",
                scope_id="scope:unknown",
                source_binding=binding,
                entity_profile=make_entity_profile(
                    "wikidict:title:1", "encyclopedia_entity", namespace_status="unknown"
                ),
                source_catalog=self.catalog,
            )
        self.assertEqual(caught.exception.code, "source_scope")

    def test_unacquired_lexical_source_is_typed_source_unavailable(self):
        source = self.catalog["sources"][1]
        binding = {
            "schema_version": "hapa.language.evidence-source-binding.v1",
            "source_id": source["source_id"],
            "source_revision": "invented",
            "artifact_sha256": "a" * 64,
            "record_locator": "invented",
            "independence_key": "invented",
            "source_role": "lexical_sense",
            "acquisition_status": "acquired_verified",
            "license_plane": source["license_plane"],
            "license_expression": source["license"]["expression"],
            "rights_status": "record_rights_verified",
            "attribution": "invented",
            "export_policy": source["license"]["export_policy"],
            "backup_policy": source["license"]["local_backup_policy"],
            "network_used": False,
        }
        with self.assertRaises(OpportunityEvidenceError) as caught:
            make_lexical_sense_record(
                mode="production",
                source_native_id="invented",
                sense_version="v1",
                language="en",
                lemma_text="invented",
                part_of_speech="noun",
                definition_text="invented",
                scope_id="scope:invented",
                source_binding=binding,
                entity_profile=make_entity_profile("invented", "lexical_entry"),
                source_catalog=self.catalog,
            )
        self.assertEqual(caught.exception.code, "source_unavailable")


class EvidenceIndexContractTests(unittest.TestCase):
    def setUp(self):
        self.world = FixtureWorld()

    def tearDown(self):
        self.world.close()

    def test_core_six_exact_adapters_index_without_lexical_inference(self):
        records = [
            self.world.make_sense(language, language)
            for language in CORE_LANGUAGES
        ]
        receipt = self.world.index.ingest_lexical_senses(iter(records))
        self.assertEqual(receipt["processed"], 6)
        self.assertEqual(receipt["inserted"], 6)
        for record in records:
            self.assertEqual(
                record["lemma_adapter"]["source"]["exact_text"],
                record["lemma_text"],
            )
            self.assertFalse(
                record["lemma_adapter"]["truth_boundary"]["lexical_analysis_claimed"]
            )
            self.assertEqual(
                self.world.index.get_sense(record["sense_id"]), record
            )

    def test_adapter_drift_unknown_fields_and_identity_tampering_fail_closed(self):
        record = self.world.make_sense("ja", "ja")
        mutations = []
        adapter = copy.deepcopy(record)
        adapter["lemma_adapter"]["source"]["exact_text"] = "偽"
        mutations.append((adapter, "adapter_drift"))
        unknown = copy.deepcopy(record)
        unknown["surprise"] = True
        mutations.append((unknown, "unknown_field"))
        identity = copy.deepcopy(record)
        identity["sense_id"] = "fixture:wrong"
        mutations.append((identity, "sense_identity"))
        authority = copy.deepcopy(record)
        authority["truth_status"] = "community_attested"
        mutations.append((authority, "truth_status"))
        for value, code in mutations:
            with self.subTest(code=code):
                with self.assertRaises(OpportunityEvidenceError) as caught:
                    validate_lexical_sense_record(
                        value, mode="synthetic_fixture"
                    )
                self.assertEqual(caught.exception.code, code)

    def test_streaming_chunk_limit_rolls_back_atomically(self):
        first = self.world.make_sense("en", "first")
        second = self.world.make_sense("it", "second")
        with self.assertRaises(OpportunityEvidenceError) as caught:
            self.world.index.ingest_lexical_senses(
                (record for record in (first, second)), max_records=1
            )
        self.assertEqual(caught.exception.code, "ingest_limit")
        self.assertEqual(self.world.index.integrity_report()["counts"]["lexical_senses"], 0)

    def test_exact_replay_is_idempotent_and_identity_conflict_is_rejected(self):
        record = self.world.make_sense("en", "replay")
        first = self.world.index.ingest_lexical_senses([record])
        second = self.world.index.ingest_lexical_senses([copy.deepcopy(record)])
        self.assertEqual(first["inserted"], 1)
        self.assertEqual(second["replayed"], 1)
        changed = copy.deepcopy(record)
        changed["definition_text"] = "changed synthetic definition"
        import hashlib

        changed["definition_sha256"] = hashlib.sha256(
            changed["definition_text"].encode("utf-8")
        ).hexdigest()
        with self.assertRaises(OpportunityEvidenceError) as caught:
            self.world.index.ingest_lexical_senses([changed])
        self.assertEqual(caught.exception.code, "identity_conflict")

    def test_sqlite_evidence_rows_are_immutable_and_integrity_is_deterministic(self):
        record = self.world.make_sense("en", "immutable")
        self.world.ingest_senses(record)
        first = self.world.index.integrity_report()
        second = self.world.index.integrity_report()
        self.assertEqual(first, second)
        self.assertTrue(first["ok"])
        with self.world.index._connect() as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE lexical_senses SET language='it' WHERE sense_id=?",
                    (record["sense_id"],),
                )

    def test_usage_exact_span_and_same_language_sense_are_enforced(self):
        sense = self.world.make_sense("vi", "vi")
        self.world.ingest_senses(sense)
        usage = self.world.make_usage(sense, "vi")
        receipt = self.world.index.ingest_usage_evidence([usage])
        self.assertEqual(receipt["inserted"], 1)

        wrong_span = copy.deepcopy(usage)
        wrong_span["match_start"] += 1
        with self.assertRaises(OpportunityEvidenceError) as caught:
            validate_usage_evidence_record(wrong_span, mode="synthetic_fixture")
        self.assertEqual(caught.exception.code, "exact_match")

        orphan = copy.deepcopy(usage)
        orphan["sense_id"] = "fixture:missing"
        # Recompute the constructor-level identity by making a valid orphan.
        orphan = make_usage_evidence_record(
            mode="synthetic_fixture",
            source_native_id="fixture:native:orphan",
            language="vi",
            sense_id="fixture:missing",
            expression_text="xanh",
            context_text="xanh",
            match_start=0,
            match_end=4,
            usage_branch="exact_lexeme",
            source_binding=make_fixture_source_binding(
                "fixture:source:usage:orphan",
                "monolingual_usage",
                "fixture:usage:orphan",
            ),
            entity_profile=make_entity_profile(
                "fixture:entity:usage:orphan", "usage_context"
            ),
        )
        with self.assertRaises(OpportunityEvidenceError) as caught:
            self.world.index.ingest_usage_evidence([orphan])
        self.assertEqual(caught.exception.code, "sense_reference")

    def test_frequency_and_dispersion_are_raw_scoped_counts_not_cross_language_scores(self):
        sense = self.world.make_sense("ko", "frequency")
        self.world.ingest_senses(sense)
        frequency = make_frequency_observation(
            "fixture:scope:frequency",
            occurrence_count=7,
            token_denominator=100,
            document_denominator=10,
        )
        dispersion = make_dispersion_observation(
            "fixture:scope:dispersion",
            document_hit_count=4,
            document_count=10,
            partition_hit_count=2,
            partition_count=3,
            partition_dimension="domain",
        )
        usage = self.world.make_usage(
            sense,
            "frequency",
            frequency_observation=frequency,
            dispersion_observation=dispersion,
        )
        self.world.index.ingest_usage_evidence([usage])
        loaded = self.world.index.get_usage(usage["usage_id"])
        self.assertEqual(loaded["frequency_observation"]["occurrence_count"], 7)
        self.assertEqual(loaded["dispersion_observation"]["partition_hit_count"], 2)
        self.assertFalse(
            loaded["frequency_observation"]["comparable_across_languages"]
        )
        self.assertFalse(
            loaded["dispersion_observation"]["comparable_across_languages"]
        )

        unsafe = copy.deepcopy(frequency)
        unsafe["comparable_across_languages"] = True
        with self.assertRaises(OpportunityEvidenceError) as caught:
            validate_frequency_observation(unsafe)
        self.assertEqual(caught.exception.code, "frequency")

        impossible = copy.deepcopy(dispersion)
        impossible["document_hit_count"] = 11
        with self.assertRaises(OpportunityEvidenceError) as caught:
            validate_dispersion_observation(impossible)
        self.assertEqual(caught.exception.code, "dispersion")

    def test_alignment_requires_real_indexed_senses_and_valid_counterevidence(self):
        source = self.world.make_sense("ja", "ja")
        target = self.world.make_sense("ko", "ko")
        self.world.ingest_senses(source, target)
        invalid = self.world.make_edge(source, target, "invalid")
        invalid["support_kind"] = "counterevidence"
        with self.assertRaises(OpportunityEvidenceError) as caught:
            validate_alignment_edge_record(invalid, mode="synthetic_fixture")
        self.assertEqual(caught.exception.code, "counterevidence")

        edge = self.world.make_edge(source, target, "valid")
        self.world.index.ingest_alignment_edges([edge])
        self.assertEqual(self.world.index.get_alignment(edge["alignment_id"]), edge)

    def test_index_refuses_symlink_and_hardlink_database_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            real = root / "real.sqlite3"
            real.write_bytes(b"")
            symlink = root / "link.sqlite3"
            symlink.symlink_to(real)
            with self.assertRaises(OpportunityEvidenceError) as caught:
                OpportunityEvidenceIndex(symlink, mode="synthetic_fixture")
            self.assertEqual(caught.exception.code, "unsafe_path")

            hardlink = root / "hard.sqlite3"
            os.link(real, hardlink)
            with self.assertRaises(OpportunityEvidenceError) as caught:
                OpportunityEvidenceIndex(hardlink, mode="synthetic_fixture")
            self.assertEqual(caught.exception.code, "unsafe_path")


class ConceptGraphAndEnsembleTests(unittest.TestCase):
    def setUp(self):
        self.world = FixtureWorld()

    def tearDown(self):
        self.world.close()

    def test_concept_graph_uses_explicit_edges_and_hard_bounds(self):
        senses = [
            self.world.make_sense(language, language)
            for language in ("en", "it", "ja", "zh")
        ]
        self.world.index.ingest_lexical_senses(senses)
        edges = [
            self.world.make_edge(senses[index], senses[index + 1], "edge-%d" % index)
            for index in range(3)
        ]
        self.world.index.ingest_alignment_edges(edges)
        first = self.world.index.build_concept_graph(
            senses[0]["sense_id"], max_depth=3, max_nodes=3, max_edges=2
        )
        second = self.world.index.build_concept_graph(
            senses[0]["sense_id"], max_depth=3, max_nodes=3, max_edges=2
        )
        self.assertEqual(first, second)
        self.assertTrue(first["truncated"])
        self.assertLessEqual(first["node_count"], 3)
        self.assertLessEqual(first["edge_count"], 2)
        self.assertEqual(
            first["graph_semantics"],
            "explicit_source_edges_only_no_ontology_or_truth_inference",
        )
        self.assertFalse(first["accepted_for_teaching"])

    def test_all_thirty_directed_pairs_are_direct_not_english_pivoted(self):
        senses = {
            language: self.world.make_sense(language, language)
            for language in CORE_LANGUAGES
        }
        self.world.index.ingest_lexical_senses(senses.values())
        usages = [
            self.world.make_usage(
                sense,
                language,
                independence_key="fixture:usage:%s" % language,
            )
            for language, sense in senses.items()
        ]
        self.world.index.ingest_usage_evidence(usages)
        edges = [
            self.world.make_edge(
                senses[source],
                senses[target],
                "%s-%s" % (source, target),
                independence_key="fixture:lexical:%s:%s" % (source, target),
            )
            for source, target in DIRECTED_LANGUAGE_PAIRS
        ]
        self.world.index.ingest_alignment_edges(edges)
        engine = GapDiscoveryEngine(self.world.index)
        run = engine.discover_all_directions(max_source_senses_per_language=1)
        self.assertEqual(run["direction_count"], 30)
        self.assertEqual(run["candidate_count"], 30)
        self.assertEqual(
            {(row["source_language"], row["target_language"]) for row in run["directions"]},
            set(DIRECTED_LANGUAGE_PAIRS),
        )
        self.assertTrue(all(row["candidate_count"] == 1 for row in run["directions"]))
        ja_ko = engine.discover_pair(senses["ja"]["sense_id"], "ko")
        self.assertEqual(ja_ko["source_language"], "ja")
        self.assertEqual(ja_ko["target_language"], "ko")
        self.assertEqual(ja_ko["target_sense_ids"], [senses["ko"]["sense_id"]])
        self.assertFalse(
            any("english_pivot" in method for method in ja_ko["ensemble_methods"])
        )
        self.assertEqual(run["claim_status"], "synthetic_fixture_not_linguistic_evidence")
        self.assertFalse(run["accepted_for_teaching"])
        expected_families = [
            "direct_asymmetry",
            "cycle_asymmetry",
            "sense_split_merge_colexification",
            "hypernym_mismatch",
            "mwe_paraphrase_compression",
            "morphology_syntax",
            "translation_entropy",
            "local_embedding_csls_stability",
        ]
        self.assertEqual(
            [row["family_id"] for row in ja_ko["generator_families"]],
            expected_families,
        )
        embedding = ja_ko["generator_families"][-1]
        self.assertEqual(embedding["status"], "unavailable_resource_gap")
        self.assertIsNone(embedding["metric_basis_points"])
        self.assertIsNone(embedding["model_score"])

    def test_direct_and_cycle_asymmetry_are_signals_not_absence_claims(self):
        source = self.world.make_sense("ja", "source")
        target = self.world.make_sense("ko", "target")
        self.world.ingest_senses(source, target)
        engine = GapDiscoveryEngine(self.world.index)
        missing = engine.discover_pair(source["sense_id"], "ko")
        direct = missing["generator_families"][0]
        self.assertEqual(direct["family_id"], "direct_asymmetry")
        self.assertEqual(direct["status"], "synthetic_fixture_signal")
        self.assertEqual(missing["evidence_status"], "mapping_gap_candidate")

        usage = self.world.make_usage(target, "target")
        edge = self.world.make_edge(source, target, "one-way")
        self.world.index.ingest_usage_evidence([usage])
        self.world.index.ingest_alignment_edges([edge])
        one_way = engine.discover_pair(source["sense_id"], "ko")
        cycle = one_way["generator_families"][1]
        self.assertEqual(cycle["family_id"], "cycle_asymmetry")
        self.assertEqual(cycle["status"], "synthetic_fixture_signal")
        self.assertEqual(cycle["signal_ids"], [edge["alignment_id"]])
        self.assertEqual(one_way["claim_status"], "synthetic_fixture_not_linguistic_evidence")

    def test_translation_entropy_uses_integer_source_bounded_dispersion_proxy(self):
        source = self.world.make_sense("en", "source")
        target_a = self.world.make_sense("it", "target-a", lemma="blu")
        target_b = self.world.make_sense("it", "target-b", lemma="azzurro")
        self.world.ingest_senses(source, target_a, target_b)
        usage_a = self.world.make_usage(
            target_a,
            "usage-a",
            frequency_observation=make_frequency_observation(
                "fixture:freq:a",
                occurrence_count=3,
                token_denominator=10,
                document_denominator=2,
            ),
        )
        usage_b = self.world.make_usage(
            target_b,
            "usage-b",
            frequency_observation=make_frequency_observation(
                "fixture:freq:b",
                occurrence_count=1,
                token_denominator=10,
                document_denominator=2,
            ),
        )
        self.world.index.ingest_usage_evidence([usage_a, usage_b])
        edges = [
            self.world.make_edge(source, target_a, "a"),
            self.world.make_edge(source, target_b, "b"),
        ]
        self.world.index.ingest_alignment_edges(edges)
        candidate = GapDiscoveryEngine(self.world.index).discover_pair(
            source["sense_id"], "it"
        )
        entropy = candidate["generator_families"][6]
        self.assertEqual(entropy["family_id"], "translation_entropy")
        self.assertEqual(entropy["status"], "synthetic_fixture_signal")
        self.assertEqual(entropy["metric_basis_points"], 2500)
        self.assertIsNone(entropy["model_score"])

    def test_missing_alignment_is_no_evidence_not_absence(self):
        source = self.world.make_sense("en", "source")
        self.world.ingest_senses(source)
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["evidence_status"], "mapping_gap_candidate")
        self.assertEqual(candidate["target_sense_ids"], [])
        filtered = engine.filter_candidate(candidate)
        self.assertEqual(filtered["decision"], "review_required")
        classification = engine.classify_candidate(candidate, filtered)
        self.assertEqual(classification["target_realization"], "no_evidence")
        self.assertEqual(
            classification["taxonomy_truth_status"],
            "not_applicable_synthetic_fixture",
        )
        self.assertFalse(classification["eligible_for_opportunity_revision"])

    def test_alignment_without_usage_routes_to_resource_repair(self):
        source = self.world.make_sense("en", "source")
        target = self.world.make_sense("it", "target")
        self.world.ingest_senses(source, target)
        edge = self.world.make_edge(source, target, "edge")
        self.world.index.ingest_alignment_edges([edge])
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["evidence_status"], "resource_gap")
        filtered = engine.filter_candidate(candidate)
        self.assertEqual(filtered["decision"], "blocked")
        classification = engine.classify_candidate(candidate, filtered)
        self.assertEqual(classification["target_realization"], "resource_gap")
        self.assertFalse(classification["eligible_for_card_drafting"])


class ArtifactFilterAndClassifierTests(unittest.TestCase):
    def setUp(self):
        self.world = FixtureWorld()

    def tearDown(self):
        self.world.close()

    def _classification(self, **kwargs):
        source, _target, _usage, _edge = self.world.complete_pair(**kwargs)
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], kwargs.get("target_language", "it"))
        filtered = engine.filter_candidate(candidate)
        classified = engine.classify_candidate(candidate, filtered)
        return candidate, filtered, classified

    def test_exact_lexeme_positive_mechanics_remain_synthetic_only(self):
        candidate, filtered, classified = self._classification()
        self.assertEqual(filtered["decision"], "pass")
        self.assertEqual(classified["target_realization"], "exact_lexeme")
        self.assertEqual(
            classified["taxonomy_truth_status"],
            "not_applicable_synthetic_fixture",
        )
        self.assertEqual(classified["route"], "fixture_test_only")
        self.assertFalse(classified["eligible_for_opportunity_revision"])
        self.assertFalse(classified["eligible_for_card_drafting"])
        self.assertFalse(classified["accepted_for_teaching"])
        self.assertEqual(candidate["claim_status"], "synthetic_fixture_not_linguistic_evidence")

    def test_semantic_relation_branches_are_not_collapsed(self):
        expected = {
            "broader": "broader",
            "narrower": "narrower",
            "partial_overlap": "partial_overlap",
            "target_colexifies_senses": "target_colexifies_senses",
        }
        for index, (relationship, realization) in enumerate(expected.items()):
            with self.subTest(relationship=relationship):
                world = FixtureWorld()
                try:
                    source, _target, _usage, _edge = world.complete_pair(
                        relationship=relationship,
                        source_key="source-%d" % index,
                        target_key="target-%d" % index,
                    )
                    engine = GapDiscoveryEngine(world.index)
                    candidate = engine.discover_pair(source["sense_id"], "it")
                    classification = engine.classify_candidate(candidate)
                    self.assertEqual(classification["target_realization"], realization)
                finally:
                    world.close()

    def test_mwe_morphology_paraphrase_borrowing_and_culture_branches(self):
        cases = (
            (
                "lexicalized_mwe",
                {"branch": "lexicalized_mwe", "target_multiword": "lexicalized_mwe"},
            ),
            (
                "productive_morphology_or_grammar",
                {
                    "branch": "productive_morphology_or_grammar",
                    "target_morphology": "explicit_source_analysis",
                },
            ),
            ("free_paraphrase", {"branch": "free_paraphrase"}),
            (
                "borrowing_or_transliteration",
                {"branch": "borrowing_or_transliteration"},
            ),
            (
                "culture_referential_lacuna",
                {
                    "branch": "culture_referential_lacuna",
                    "target_culture": "fixture cultural practice scope",
                },
            ),
        )
        for index, (expected, options) in enumerate(cases):
            with self.subTest(expected=expected):
                world = FixtureWorld()
                try:
                    options = dict(options)
                    options.update(
                        {
                            "source_key": "source-%d" % index,
                            "target_key": "target-%d" % index,
                        }
                    )
                    source, _target, _usage, _edge = world.complete_pair(**options)
                    engine = GapDiscoveryEngine(world.index)
                    candidate = engine.discover_pair(source["sense_id"], "it")
                    filtered = engine.filter_candidate(candidate)
                    classification = engine.classify_candidate(candidate, filtered)
                    self.assertEqual(classification["target_realization"], expected)
                    if expected == "culture_referential_lacuna":
                        self.assertEqual(filtered["decision"], "review_required")
                        self.assertIn(
                            "community_scope_review_required",
                            classification["evidence_obligations"],
                        )
                finally:
                    world.close()

    def test_register_mismatch_is_preserved_as_review_obligation(self):
        _candidate, filtered, classified = self._classification(
            source_register="formal",
            target_register="informal",
            usage_register="informal",
        )
        self.assertEqual(filtered["decision"], "review_required")
        self.assertIn("register_scope_mismatch", classified["evidence_obligations"])
        self.assertEqual(classified["target_realization"], "exact_lexeme")

    def test_explicit_variants_are_source_linked_and_never_silently_collapsed(self):
        source = self.world.make_sense("en", "source")
        target = self.world.make_sense(
            "it",
            "target",
            explicit_variants=[
                {
                    "text": "bluette-fixture",
                    "relation": "orthographic_variant",
                    "evidence_id": "fixture:variant:evidence:1",
                }
            ],
        )
        self.world.ingest_senses(source, target)
        usage = self.world.make_usage(target, "target")
        edge = self.world.make_edge(source, target, "edge")
        self.world.index.ingest_usage_evidence([usage])
        self.world.index.ingest_alignment_edges([edge])
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["signal_counts"]["explicit_variant_count"], 1)
        filtered = engine.filter_candidate(candidate)
        self.assertEqual(filtered["decision"], "review_required")
        self.assertIn(
            "explicit_variant_scope_review_required",
            {reason["code"] for reason in filtered["reasons"]},
        )
        classification = engine.classify_candidate(candidate, filtered)
        self.assertEqual(classification["target_realization"], "exact_lexeme")
        self.assertFalse(classification["eligible_for_opportunity_revision"])

    def test_unavailable_frequency_and_dispersion_remain_review_debt(self):
        source = self.world.make_sense("en", "source")
        target = self.world.make_sense("it", "target")
        self.world.ingest_senses(source, target)
        usage = self.world.make_usage(
            target,
            "target",
            frequency_observation=make_frequency_observation(
                "fixture:frequency:unavailable"
            ),
            dispersion_observation=make_dispersion_observation(
                "fixture:dispersion:unavailable"
            ),
        )
        edge = self.world.make_edge(source, target, "edge")
        self.world.index.ingest_usage_evidence([usage])
        self.world.index.ingest_alignment_edges([edge])
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["signal_counts"]["frequency_observation_count"], 0)
        self.assertEqual(candidate["signal_counts"]["dispersion_observation_count"], 0)
        filtered = engine.filter_candidate(candidate)
        codes = {reason["code"] for reason in filtered["reasons"]}
        self.assertIn("usage_frequency_observation_required", codes)
        self.assertIn("usage_dispersion_observation_required", codes)

    def test_entity_namespace_and_artifact_records_are_blocked(self):
        cases = (
            ("proper_name", "not_applicable", None, (), "excluded_entity_kind"),
            ("lexical_entry", "verified_non_main", 14, (), "ineligible_namespace"),
            ("lexical_entry", "verified_main", 0, ("markup_fragment",), "artifact_flagged"),
        )
        for index, (entity, namespace, number, flags, expected_code) in enumerate(cases):
            with self.subTest(expected_code=expected_code):
                world = FixtureWorld()
                try:
                    source = world.make_sense("en", "source-%d" % index)
                    target = world.make_sense(
                        "it",
                        "target-%d" % index,
                        entity_kind=entity,
                        namespace_status=namespace,
                        numeric_namespace=number,
                        artifact_flags=flags,
                    )
                    world.ingest_senses(source, target)
                    usage = world.make_usage(target, "usage-%d" % index)
                    edge = world.make_edge(source, target, "edge-%d" % index)
                    world.index.ingest_usage_evidence([usage])
                    world.index.ingest_alignment_edges([edge])
                    engine = GapDiscoveryEngine(world.index)
                    candidate = engine.discover_pair(source["sense_id"], "it")
                    filtered = engine.filter_candidate(candidate)
                    self.assertEqual(filtered["decision"], "blocked")
                    self.assertIn(expected_code, {reason["code"] for reason in filtered["reasons"]})
                    classification = engine.classify_candidate(candidate, filtered)
                    self.assertEqual(classification["target_realization"], "resource_gap")
                finally:
                    world.close()

    def test_mwe_morphology_and_culture_labels_require_explicit_support(self):
        cases = (
            ("lexicalized_mwe", {}, "mwe_analysis_missing"),
            (
                "productive_morphology_or_grammar",
                {},
                "morphology_analysis_missing",
            ),
            ("culture_referential_lacuna", {}, "culture_scope_missing"),
        )
        for index, (branch, options, expected_code) in enumerate(cases):
            with self.subTest(branch=branch):
                world = FixtureWorld()
                try:
                    source, _target, _usage, _edge = world.complete_pair(
                        branch=branch,
                        source_key="source-%d" % index,
                        target_key="target-%d" % index,
                        **options
                    )
                    engine = GapDiscoveryEngine(world.index)
                    candidate = engine.discover_pair(source["sense_id"], "it")
                    filtered = engine.filter_candidate(candidate)
                    self.assertIn(expected_code, {reason["code"] for reason in filtered["reasons"]})
                    self.assertEqual(filtered["decision"], "blocked")
                finally:
                    world.close()

    def test_evidence_independence_is_enforced_by_declared_custody(self):
        source, _target, _usage, _edge = self.world.complete_pair(
            lexical_independence="fixture:shared",
            usage_independence="fixture:shared",
        )
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["evidence_status"], "resource_gap")
        filtered = engine.filter_candidate(candidate)
        codes = {reason["code"] for reason in filtered["reasons"]}
        self.assertIn("evidence_channels_not_independent", codes)
        classification = engine.classify_candidate(candidate, filtered)
        self.assertEqual(classification["target_realization"], "resource_gap")

    def test_counterevidence_is_never_silently_discarded(self):
        source, target, _usage, _edge = self.world.complete_pair()
        counter = self.world.make_edge(
            source,
            target,
            "counter",
            relationship="non_equivalent",
            support_kind="counterevidence",
            independence_key="fixture:counterevidence",
        )
        self.world.index.ingest_alignment_edges([counter])
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        self.assertEqual(candidate["counterevidence_ids"], [counter["alignment_id"]])
        filtered = engine.filter_candidate(candidate)
        self.assertIn(
            "unadjudicated_counterevidence",
            {reason["code"] for reason in filtered["reasons"]},
        )
        classification = engine.classify_candidate(candidate, filtered)
        self.assertEqual(classification["target_realization"], "resource_gap")

    def test_conflicting_usage_branches_return_no_evidence(self):
        source, target, _usage, _edge = self.world.complete_pair()
        second = self.world.make_usage(
            target,
            "second-usage",
            "free_paraphrase",
            independence_key="fixture:usage:second",
        )
        self.world.index.ingest_usage_evidence([second])
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        classification = engine.classify_candidate(candidate)
        self.assertEqual(classification["target_realization"], "no_evidence")
        self.assertIn(
            "conflicting_usage_branches_require_adjudication",
            classification["evidence_obligations"],
        )

    def test_candidate_filter_and_classification_digests_and_authority_are_closed(self):
        source, _target, _usage, _edge = self.world.complete_pair()
        engine = GapDiscoveryEngine(self.world.index)
        candidate = engine.discover_pair(source["sense_id"], "it")
        filtered = engine.filter_candidate(candidate)
        classified = engine.classify_candidate(candidate, filtered)
        self.assertEqual(validate_gap_candidate(copy.deepcopy(candidate)), candidate)
        self.assertEqual(validate_gap_filter_result(copy.deepcopy(filtered)), filtered)
        self.assertEqual(validate_gap_classification(copy.deepcopy(classified)), classified)

        extra = copy.deepcopy(candidate)
        extra["surprise"] = True
        with self.assertRaises(GapDiscoveryError) as caught:
            validate_gap_candidate(extra)
        self.assertEqual(caught.exception.code, "unknown_field")

        digest = copy.deepcopy(filtered)
        digest["filter_sha256"] = "0" * 64
        with self.assertRaises(GapDiscoveryError) as caught:
            validate_gap_filter_result(digest)
        self.assertEqual(caught.exception.code, "filter_digest")

        authority = copy.deepcopy(classified)
        authority["accepted_for_teaching"] = True
        with self.assertRaises(GapDiscoveryError) as caught:
            validate_gap_classification(authority)
        self.assertEqual(caught.exception.code, "authority")


if __name__ == "__main__":
    unittest.main()
