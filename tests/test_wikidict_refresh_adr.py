import hashlib
import itertools
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ADR = ROOT / "docs" / "adr" / "0009-current-wikidict-refresh-route.md"
DECISION = ROOT / "docs" / "adr" / "wikidict-refresh-decision.v1.json"
FIXTURE = ROOT / "docs" / "adr" / "fixtures" / "wikidict-refresh-parity.v1.json"
LANGUAGES = ["en", "it", "ja", "zh", "vi", "ko"]


EXPECTED_ARTIFACTS = {
    "enwiki-20260701-page.sql.gz": (2414265846, "cb3b497c25f0a65ab005f286d280fef0dad8a910"),
    "enwiki-20260701-page_props.sql.gz": (456601516, "0d12cd9cf517ce29fd16d85beb5a454be116cd9b"),
    "enwiki-20260701-redirect.sql.gz": (184334197, "79b4557b26580acfcd73334b4e0f1f3aef6029d4"),
    "itwiki-20260701-page.sql.gz": (291147435, "bdbe5c728fe1fc9da0c741ebb81b7c8b33d88917"),
    "itwiki-20260701-page_props.sql.gz": (61771564, "fc18de30102ecd18ec395a69e11ebdc7567200ee"),
    "itwiki-20260701-redirect.sql.gz": (14582183, "10b2cec15716a7ff1ac4ddf2b711d1fcc503c2ad"),
    "jawiki-20260701-page.sql.gz": (169171139, "0733a3d9f1b29c48f9d99cd7d712b6fe6930a20f"),
    "jawiki-20260701-page_props.sql.gz": (59385886, "a541ae8ea328dc59e6cfed84b42b447af7a5bccf"),
    "jawiki-20260701-redirect.sql.gz": (13947316, "788e2c037cfd6028a208edd03285b584f29c862a"),
    "zhwiki-20260701-page.sql.gz": (281976273, "c5ce529023ca8fe375075ac394eba8cd1db49806"),
    "zhwiki-20260701-page_props.sql.gz": (52910328, "a02b6244486c57278cf45e9c93253c6ae4534a49"),
    "zhwiki-20260701-redirect.sql.gz": (18634632, "1bafe36c692738845600deb5c713b0418c868b70"),
    "viwiki-20260701-page.sql.gz": (130068563, "c2c693df664a00afff6e573ffbf6a6c5efc27922"),
    "viwiki-20260701-page_props.sql.gz": (33783204, "87f3deae4527c56315da679db563dfe061051e45"),
    "viwiki-20260701-redirect.sql.gz": (4373498, "fbba46f3eb54782423bfcaf5c0bcf496ce303762"),
    "kowiki-20260701-page.sql.gz": (114943860, "5cacf7b27e5320c4ade60c66f2a6a18d55fafe7c"),
    "kowiki-20260701-page_props.sql.gz": (21524565, "5eb506f3c9c9d91dc9dddff6b86ccc02df394e54"),
    "kowiki-20260701-redirect.sql.gz": (9850393, "977bf1069fbbc213dcaf8148fac4fb85389670a5"),
}


def load(path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def canonical_selected_projection(fixture):
    pages = {(row["language"], row["page_id"]): row for row in fixture["pages"]}
    qids_by_page = {
        (row["language"], row["page_id"]): row["value"]
        for row in fixture["page_props"]
        if row["property"] == "wikibase_item"
    }
    by_qid = {}
    for key, qid in qids_by_page.items():
        page = pages[key]
        if page["namespace"] != 0 or page["is_redirect"]:
            continue
        by_qid.setdefault(qid, {})[page["language"]] = page

    edges = set()
    for qid, members in by_qid.items():
        for source, target in itertools.permutations(sorted(members), 2):
            edges.add((source, target, qid))

    canonical_by_title = {
        (row["language"], row["namespace"], row["title"]): row
        for row in fixture["pages"]
        if row["namespace"] == 0 and not row["is_redirect"]
    }
    aliases = []
    for redirect in fixture["redirects"]:
        source = pages[(redirect["language"], redirect["source_page_id"])]
        target = canonical_by_title[
            (redirect["language"], redirect["target_namespace"], redirect["target_title"])
        ]
        aliases.append(
            {
                "language": redirect["language"],
                "title": source["title"],
                "target_title": target["title"],
                "qid": qids_by_page[(target["language"], target["page_id"])],
                "alias_kind": "wikipedia_redirect",
            }
        )
    return by_qid, edges, aliases


def langlinks_projection(fixture):
    pages = {(row["language"], row["page_id"]): row for row in fixture["pages"]}
    canonical_by_title = {
        (row["language"], row["title"]): row
        for row in fixture["pages"]
        if row["namespace"] == 0 and not row["is_redirect"]
    }
    edges = set()
    for row in fixture["langlinks"]:
        source = pages[(row["source_language"], row["source_page_id"])]
        target = canonical_by_title[(row["target_language"], row["target_title"])]
        if source["namespace"] == 0 and not source["is_redirect"]:
            edges.add((source["language"], target["language"]))
    return edges


def wikidata_projection(fixture):
    edges = set()
    aliases = []
    for entity in fixture["wikidata_entities"]:
        sites = {
            wiki.removesuffix("wiki"): value
            for wiki, value in entity["sitelinks"].items()
            if wiki.removesuffix("wiki") in LANGUAGES
        }
        for source, target in itertools.permutations(sorted(sites), 2):
            edges.add((source, target, entity["id"]))
        for language, values in entity["aliases"].items():
            aliases.extend(
                {
                    "language": language,
                    "value": value["value"],
                    "alias_kind": "wikidata_entity_alias",
                }
                for value in values
            )
    return edges, aliases


class WikiDictRefreshADRTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.decision = load(DECISION)
        cls.fixture = load(FIXTURE)

    def test_adr_records_all_required_options_semantics_and_sources(self):
        rendered = ADR.read_text(encoding="utf-8")
        for value in (
            "Frozen legacy WikiDict seed",
            "page + page_props",
            "page + langlinks",
            "Full Wikidata entity JSON",
            "4,333,272,398",
            "20260701",
            "vi→ko",
            "ko→vi",
            "wikipedia_redirect",
            "never a lexical",
        ):
            self.assertIn(value, rendered)
        for url in self.decision["official_sources"].values():
            self.assertIn(url, rendered)

    def test_decision_has_one_truth_safe_selected_route(self):
        value = self.decision
        self.assertEqual(value["schema"], "hapa.wikidict-refresh-decision.v1")
        self.assertEqual(value["languages"], LANGUAGES)
        selected = [option for option in value["options"] if option["selected"]]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["id"], value["selected_route"])
        self.assertTrue(selected[0]["qid"])
        self.assertTrue(selected[0]["numeric_namespace"])
        self.assertTrue(selected[0]["wikipedia_redirect_aliases"])
        self.assertTrue(selected[0]["vi_ko"])
        self.assertNotIn("CC0", selected[0]["license_class"].split("not_relabelled_")[0])
        self.assertEqual(value["truth_boundary"]["relation"], "interwiki_title_alignment")
        self.assertEqual(value["truth_boundary"]["missing_relation"], "coverage_unknown")
        self.assertIn("translation_equivalent", value["truth_boundary"]["forbidden_inferences"])
        self.assertIn("accepted_for_teaching", value["truth_boundary"]["forbidden_inferences"])

    def test_all_six_dumpstatus_manifests_are_dated_and_content_pinned(self):
        observation = self.decision["dumpstatus_observation"]
        self.assertEqual(observation["dumpstatus_format_version"], "0.8")
        self.assertEqual(
            observation["selected_jobs"],
            ["pagetable", "pagepropstable", "redirecttable"],
        )
        self.assertEqual(observation["required_status"], "done")
        self.assertTrue(observation["observed_at_utc"].endswith("Z"))
        self.assertTrue(observation["observed_at_local"].endswith("-07:00"))
        manifests = self.decision["dumpstatus_manifests"]
        self.assertEqual({row["language"] for row in manifests}, set(LANGUAGES))
        self.assertEqual(len(manifests), 6)
        for row in manifests:
            self.assertRegex(row["observed_sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(row["observed_bytes"], 0)
            self.assertIn("/20260701/dumpstatus.json", row["url"])
            self.assertNotIn("latest", row["url"].lower())

    def test_all_18_artifact_facts_and_canonical_digest_are_exact(self):
        rows = self.decision["selected_artifacts"]
        self.assertEqual(len(rows), 18)
        self.assertEqual({row["filename"] for row in rows}, set(EXPECTED_ARTIFACTS))
        for language in LANGUAGES:
            tables = {row["table"] for row in rows if row["language"] == language}
            self.assertEqual(tables, {"page", "page_props", "redirect"})
        for row in rows:
            self.assertEqual(
                (row["bytes"], row["official_sha1"]),
                EXPECTED_ARTIFACTS[row["filename"]],
            )
            self.assertRegex(row["official_sha1"], r"^[0-9a-f]{40}$")
            self.assertEqual(row["url"], "https://dumps.wikimedia.org/" + row["wiki"] + "/20260701/" + row["filename"])
            self.assertNotIn("latest", row["url"].lower())
            self.assertIsNone(row["local_sha256"])

        summary = self.decision["selected_manifest"]
        self.assertEqual(sum(row["bytes"] for row in rows), 4333272398)
        self.assertEqual(summary["record_count"], len(rows))
        self.assertEqual(summary["compressed_bytes"], 4333272398)
        canonical = json.dumps(
            sorted(rows, key=lambda row: (row["language"], row["table"])),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), summary["records_sha256"])

    def test_capacity_budget_passes_selected_route_and_rejects_full_wikidata(self):
        preflight = self.decision["capacity_preflight"]
        budget = preflight["budgets"]
        peak = sum(
            budget[key]
            for key in (
                "selected_compressed_artifacts_max_bytes",
                "staging_temp_max_bytes",
                "final_index_max_bytes",
                "backup_bundle_and_working_headroom_max_bytes",
            )
        )
        self.assertEqual(
            peak + budget["operating_reserve_bytes"],
            budget["minimum_free_before_start_bytes"],
        )
        self.assertGreaterEqual(preflight["free_bytes"], budget["minimum_free_before_start_bytes"])
        self.assertLessEqual(
            self.decision["selected_manifest"]["compressed_bytes"],
            budget["selected_compressed_artifacts_max_bytes"],
        )
        self.assertLessEqual(budget["io_chunk_max_bytes"], budget["process_rss_max_bytes"])
        self.assertEqual(
            budget["fetch_max_seconds"] + budget["transform_max_seconds"] + budget["backup_max_seconds"],
            budget["end_to_end_max_seconds"],
        )
        wikidata = self.decision["full_wikidata_diagnostic_only"]
        self.assertEqual(wikidata["capacity_result"], "fail")
        self.assertIn("never_acquire_latest", wikidata["policy"])
        full_wikidata_floor = (
            wikidata["unpinned_latest_bzip2_bytes"]
            + budget["final_index_max_bytes"]
            + budget["backup_bundle_and_working_headroom_max_bytes"]
            + budget["operating_reserve_bytes"]
        )
        self.assertGreater(full_wikidata_floor, preflight["free_bytes"])
        selected_urls = {row["url"] for row in self.decision["selected_artifacts"]}
        self.assertNotIn(wikidata["unpinned_latest_bzip2_url"], selected_urls)
        self.assertNotIn(wikidata["unpinned_latest_gzip_url"], selected_urls)

    def test_acquisition_and_rollback_fail_closed(self):
        acquisition = self.decision["acquisition_policy"]
        self.assertTrue(acquisition["require_common_dated_snapshot"])
        self.assertTrue(acquisition["require_dump_job_done"])
        self.assertTrue(acquisition["require_official_sha1"])
        self.assertTrue(acquisition["compute_and_pin_local_sha256_before_publish"])
        self.assertFalse(acquisition["allow_latest_url"])
        self.assertFalse(acquisition["allow_in_place_activation"])
        self.assertFalse(acquisition["partial_objects_queryable"])
        activation = self.decision["activation_policy"]
        self.assertTrue(activation["legacy_snapshot_preserved"])
        self.assertIn("compare_and_swap", activation["activation"])
        self.assertIn("legacy", activation["rollback"])
        self.assertIn("leave_prior_active_untouched", activation["failure"])

    def test_selected_fixture_yields_qid_backed_30_direction_graph_and_vi_ko(self):
        by_qid, edges, aliases = canonical_selected_projection(self.fixture)
        expected = self.fixture["expected"]
        self.assertEqual(set(by_qid), {expected["qid"]})
        self.assertEqual(set(by_qid[expected["qid"]]), set(LANGUAGES))
        self.assertEqual(len(edges), expected["directed_edges"])
        directions = {source + ">" + target for source, target, _qid in edges}
        self.assertTrue(set(expected["required_directions"]).issubset(directions))
        self.assertEqual(len(aliases), expected["wikipedia_redirect_aliases"])
        self.assertEqual({row["alias_kind"] for row in aliases}, {"wikipedia_redirect"})
        self.assertEqual({row["qid"] for row in aliases}, {expected["qid"]})

    def test_namespace_one_page_is_excluded_despite_its_qid_property(self):
        by_qid, _edges, _aliases = canonical_selected_projection(self.fixture)
        self.assertNotIn("Q999", by_qid)
        excluded = [
            row
            for row in self.fixture["pages"]
            if row["namespace"] != 0
            and any(
                prop["language"] == row["language"] and prop["page_id"] == row["page_id"]
                for prop in self.fixture["page_props"]
            )
        ]
        self.assertEqual(len(excluded), self.fixture["expected"]["excluded_non_main_pages"])

    def test_comparison_routes_match_topic_topology_but_not_selected_semantics(self):
        _by_qid, selected, wikipedia_aliases = canonical_selected_projection(self.fixture)
        langlinks = langlinks_projection(self.fixture)
        wikidata, entity_aliases = wikidata_projection(self.fixture)
        selected_pairs = {(source, target) for source, target, _qid in selected}
        wikidata_pairs = {(source, target) for source, target, _qid in wikidata}
        self.assertEqual(langlinks, selected_pairs)
        self.assertEqual(wikidata_pairs, selected_pairs)
        self.assertEqual(len(selected_pairs), 30)
        self.assertEqual({row["alias_kind"] for row in wikipedia_aliases}, {"wikipedia_redirect"})
        self.assertEqual({row["alias_kind"] for row in entity_aliases}, {"wikidata_entity_alias"})
        self.assertEqual(len(entity_aliases), self.fixture["expected"]["wikidata_entity_aliases"])
        for entity in self.fixture["wikidata_entities"]:
            for sitelink in entity["sitelinks"].values():
                self.assertNotIn("namespace", sitelink)
                self.assertNotIn("is_redirect", sitelink)

    def test_fixture_and_decision_truth_labels_do_not_claim_live_or_lexical_proof(self):
        self.assertEqual(
            self.fixture["truth_status"],
            "synthetic_parser_fixture_not_source_or_lexical_evidence",
        )
        proof = self.decision["fixture_proof"]
        self.assertTrue(proof["synthetic"])
        self.assertIn("not_live_coverage_lexical_truth_or_pedagogy", proof["claim_limit"])
        forbidden_rendered = json.dumps(
            self.decision["truth_boundary"]["forbidden_inferences"], sort_keys=True
        )
        self.assertTrue(re.search(r"lexical_gap|untranslatable|inexpressible", forbidden_rendered))


if __name__ == "__main__":
    unittest.main()
