import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")


class IdAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, _tag, attrs):
        value = dict(attrs).get("id")
        if value:
            self.ids.append(value)


class DataFoundationUiTests(unittest.TestCase):
    def test_primary_navigation_and_operator_views_are_complete(self):
        for token in (
            'href="#data-foundation" data-view-link="data-foundation"',
            'href="#opportunities" data-view-link="opportunities"',
            'id="data-foundation" data-view="data-foundation"',
            'id="opportunities" data-view="opportunities"',
            'id="data-foundation-state" role="status" aria-live="polite"',
            'id="data-foundation-languages" role="list"',
            'id="current-refresh-state" data-state="unavailable" role="status" aria-live="polite"',
            'id="current-refresh-refresh" type="button" disabled',
            'id="current-refresh-progress" max="1" value="0"',
            'id="hybrid-projection-state" data-state="unavailable" role="status" aria-live="polite"',
            'id="hybrid-canonical-store">Unavailable</strong>',
            'id="hybrid-elasticsearch-state">Unavailable</strong>',
            'id="hybrid-redis-state">Unavailable</strong>',
            'id="hybrid-overwind-state">Unavailable</strong>',
            'id="opportunity-list" role="listbox" tabindex="0"',
            'id="opportunity-detail" tabindex="-1"',
            'id="opportunity-action-state" role="status" aria-live="polite"',
        ):
            self.assertIn(token, HTML)
        audit = IdAudit()
        audit.feed(HTML)
        self.assertEqual(len(audit.ids), len(set(audit.ids)))

    def test_six_languages_and_truthful_custody_states_are_visible_without_success_defaults(self):
        for label, code in (
            ("English", "en"), ("Italiano", "it"), ("日本語", "ja"),
            ("中文", "zh"), ("Tiếng Việt", "vi"), ("한국어", "ko"),
        ):
            self.assertIn(label, HTML)
            self.assertIn("<code>%s</code>" % code, HTML)
        combined = (HTML + APP).lower()
        for phrase in (
            "snapshot truth unavailable", "local and historical without being current",
            "partial", "stale", "current debt", "quarantined",
            "same-device copy", "not protection from device loss", "immediately free",
            "important-use/reclaimable unavailable", "build peak", "expires",
            "capacity is a short-lived observation",
            "read-only projection", "acquisition closure", "lineage pointer",
            "disposable serving", "sqlite canonical", "no socket", "alias activation",
            "reviewed card actions and lineage only", "never corpus authority",
        ):
            self.assertIn(phrase, combined)
        self.assertIn('id="data-foundation-physical-rows">—</strong>', HTML)
        self.assertIn('id="data-foundation-backup-state">Unavailable</strong>', HTML)
        self.assertNotIn("6 / 6 verified", HTML)

    def test_opportunity_filters_detail_and_candidate_boundaries_are_explicit(self):
        for node_id in (
            "opportunity-source-filter", "opportunity-target-filter", "opportunity-method-filter",
            "opportunity-domain-filter", "opportunity-status-filter", "opportunity-clear-filters",
            "opportunity-list-state", "opportunity-count", "opportunity-detail-body",
            "opportunity-actor", "opportunity-triage-action", "opportunity-reason-code",
            "opportunity-dry-run", "opportunity-triage-submit", "opportunity-mark-submit",
            "opportunity-draft-submit", "opportunity-natural-explanation",
            "opportunity-pronunciation-evidence", "opportunity-context-evidence",
            "opportunity-register-scope",
        ):
            self.assertIn('id="%s"' % node_id, HTML)
        combined = (HTML + APP).lower()
        for phrase in (
            "candidate only", "not accepted for teaching", "not published",
            "mapping seeds are not translations or lexical gaps",
            "resource gaps are data-repair work", "typed missing content",
            "calibration, confidence, and value stay separate", "review cost", "lineage",
        ):
            self.assertIn(phrase, combined)
        for action in ("needs_evidence", "shortlist", "defer", "reject", "route_data_repair", "supersede"):
            self.assertIn('value="%s"' % action, HTML)

    def test_exact_protected_routes_csrf_and_idempotency_are_wired_without_browser_bearer(self):
        for route in (
            "/v1/data-foundation/status", "/v1/opportunities",
            "/v1/data-foundation/current-refresh",
            "/v1/data-foundation/hybrid-projection",
            "/v1/opportunities/{opportunity_id}",
            "/v1/opportunities/{opportunity_id}/triage",
            "/v1/opportunities/{opportunity_id}/mark",
            "/v1/opportunities/{opportunity_id}/draft",
        ):
            self.assertIn(route, APP)
        mutation = APP.split("async function submitOpportunityMutation", 1)[1].split("function renderCardPlane", 1)[0]
        for token in (
            'method: "POST"', '"X-Hapa-CSRF": state.csrf', '"Idempotency-Key": attempt.key',
            "body: JSON.stringify(attempt.body)", "opportunityMutationAttempts.get(control)",
        ):
            self.assertIn(token, mutation)
        commands = APP.split("function opportunityMutationCommand", 1)[1].split("function renderOpportunityMutationReceipt", 1)[0]
        for field in (
            "action:", "reason_code:", "evidence_ids:", "actor_id:", "expected_version:",
            "occurred_at:", "extensions:", "dry_run:", "marker_receipt_id:", "content_inputs:",
        ):
            self.assertIn(field, commands)
        for forbidden in (
            "localStorage", "sessionStorage", "indexedDB", "document.cookie", "navigator.clipboard",
            'name="bootstrap"', 'type="password"', 'id="session-claim-value"', "/session/exchange",
        ):
            self.assertNotIn(forbidden, HTML + APP)
        self.assertIn('credentials: "same-origin"', APP)
        self.assertIn('sessionBootstrap: "/session/bootstrap"', APP)

    def test_loading_error_unauthorized_offline_empty_partial_and_stale_are_operational(self):
        combined = (HTML + APP).lower()
        for phrase in (
            "loading data foundation", "data foundation unavailable", "data foundation unauthorized",
            "data foundation offline", "partial opportunity projection", "stale opportunity projection",
            "loading opportunities", "no matching opportunities", "opportunity ledger unavailable",
            "opportunity lab unauthorized", "opportunity lab offline", "retry opportunities",
            "no opportunity selected", "opportunity detail unavailable",
        ):
            self.assertIn(phrase, combined)
        self.assertIn("existing browser content is not presented as current truth", combined)

    def test_keyboard_selection_to_detail_and_accessibility_fallbacks_are_present(self):
        for token in (
            '["ArrowDown", "ArrowUp", "Home", "End", "Enter"]',
            'event.key === "Escape" && opportunityVisible',
            'detail.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" })',
            'detail.focus({ preventScroll: true })',
            'detail.scrollTop = 0',
            'button.setAttribute("role", "option")',
            'button.setAttribute("aria-controls", "opportunity-detail")',
        ):
            self.assertIn(token, APP)
        for token in (
            "@media (max-width: 860px)", "@media (max-width: 620px)",
            "prefers-reduced-motion: reduce", "forced-colors: active",
            '.opportunity-list-item[aria-selected="true"]', ".opportunity-detail-resident",
        ):
            self.assertIn(token, CSS)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the browser model harness")
    def test_browser_model_is_closed_truthful_filterable_and_fail_closed(self):
        source = APP.split("\n(function () {", 1)[0]
        harness = source + r'''
const d = "a".repeat(64);
const status = HapaDataFoundation.status({
  schema_version:"hapa.language.data-foundation-status.v1", truth_status:"historical_partial",
  languages:[{language:"en",label:"English",snapshot_state:"historical",snapshot_id:"snapshot:en:1",local:true,verified:true,current:false,eligible_rows:12,quarantined_rows:3,raw_transcript:"DROP"}],
  corpus:{physical_rows:15,query_state:"verified"}, coverage:{direction_count:30,available_directions:20,resource_gap_directions:10},
  disk:{free_bytes:100,volume_total_bytes:1000,immediately_free_bytes:100,important_usage_available_bytes:260,important_usage_measurement_status:"measured",estimated_reclaimable_bytes:160,build_peak_bytes:120,untouched_reserve_bytes:80,available_for_start_gate_bytes:260,required_current_bytes:200,capacity_status:"capacity_ready_for_attempt_only",capacity_basis:"macos_important_usage_with_immediate_reserve",measured_at:"2026-07-16T20:00:00.000Z",expires_at:"2026-07-16T20:05:00.000Z",capacity_receipt_sha256:d,capacity_receipt_state:"live"},
  backup:{status:"verified",verified:true,storage_truth:"same_device_not_device_loss_protection",path:"/safe/backup"},
  jobs:[{job_id:"job:one",name:"Verify",state:"complete",progress_basis_points:10000,private_note:"DROP"}],
  opportunity_science:{status:"resource_debt",candidate_count:0,resource_gap_count:30,calibration_status:"pair_uncalibrated"},
  hybrid_projection:{ok:true,schema_version:"hapa.language.hybrid-projection-status.v1",truth_status:"ready_unactivated",authority:{canonical_store:"hapa_language_sqlite",active_read_fallback:"hapa_language_sqlite"},elasticsearch:{status:"ready_unactivated",reason:"all_documents_verified_alias_unchanged",expected_document_count:6,observed_document_count:6,invalid_receipt_count:0},redis:{status:"bounded_contract_only_socket_transport_not_wired"},overwind:{status:"reviewed_card_events_only_live_delivery_not_wired"},read_only:true,network_used:false,state_mutated:false,alias_activation_performed:false,sqlite_remains_canonical:true,accepted_for_teaching:false,private_endpoint:"DROP"},
  candidate_only:true,accepted_for_teaching:false,raw_attempt:"DROP"
});
const currentRefreshPayload = {
  ok:true,schema_version:"hapa.language.wikidict-current-refresh-status.v1",truth_status:"partial",snapshot_date:"20260701",
  capacity:{status:"capacity_ready_for_attempt_only",receipt_state:"live",actionable:true,measured_at:"2026-07-16T20:00:00.000Z",expires_at:"2026-07-16T20:05:00.000Z",receipt_sha256:d,private_path:"DROP"},
  acquisition:{expected_records:24,verified_records:7,partial_records:1,missing_records:16,expected_bytes:1000,verified_bytes:500,partial_bytes:50,downloaded_bytes:550,remaining_bytes:450,download_basis_points:5500,complete:false,records:[{source_url:"DROP"}]},
  snapshots:{count:1,production_count:1,synthetic_count:0,unsealed_stage_count:0,items:[{snapshot_id:"urn:hapa:language:wikidict-current-snapshot:sha256:"+d,semantic_digest:d,synthetic_fixture:false,truth_state:"current_staged",database_bytes:200,registration:{state:"missing"},deep_database_verification_performed:false,provider_path:"DROP"}]},
  lineage:{state:"absent",active_snapshot_id:null,previous_snapshot_id:null,reason_code:null,activated_at:null,current_snapshot_active:false,private_pointer:"DROP"},
  gates:{acquisition:{status:"ready",ready:true,reason_codes:[]},build:{status:"blocked",ready:false,reason_codes:["acquisition_closure_incomplete"]},activation:{status:"blocked",ready:false,reason_codes:["snapshot_registration_required"]},rollback:{status:"blocked",ready:false,reason_codes:["active_snapshot_missing"]}},
  read_only:true,state_mutated:false,network_used:false,mutation_surfaces_exposed:false,production_current_coverage_claimed:false,lexical_equivalence_claimed:false,accepted_for_teaching:false,private_note:"DROP"
};
const currentRefresh = HapaDataFoundation.currentRefresh(currentRefreshPayload);
const invalidCurrentRefresh = HapaDataFoundation.currentRefresh({schema_version:"hapa.language.wikidict-current-refresh-status.v1",read_only:true,state_mutated:true,network_used:false,mutation_surfaces_exposed:false,accepted_for_teaching:false});
const invalidCurrentRefreshMath = HapaDataFoundation.currentRefresh({...currentRefreshPayload,acquisition:{...currentRefreshPayload.acquisition,remaining_bytes:451}});
const score = {calibration_status:"pair_calibrated",scientific_confidence_basis_points:7000,total_basis_points:6500,positive_basis_points:7000,penalty_basis_points:1000,uncertainty_basis_points:2000,rank_eligible:true,route:"opportunity_review",components:{functional_leverage:8000,uncertainty:2000,review_cost:3000},hard_gates:{provenance_verified:true,rights_cleared:true,integrity_verified:true,resource_complete:true,duplicate_of:null,superseded_by:null},exclusion_reason_codes:[],blocking_counterevidence:false,score_sha256:d};
const candidate = {opportunity_id:"opportunity:en-it:one",source_language:"en",target_language:"it",source_lexical_sense_id:"sense:en:one",target_realization:"free_paraphrase",method:"direct_asymmetry",method_version:"v1",domain:"daily",truth_status:"lexical_gap_hypothesis",review_status:"bilingual_review_complete",candidate_only:true,accepted_for_teaching:false,publication_status:"not_published",lexical_evidence_ids:["evidence:lex:1"],usage_evidence_ids:["evidence:usage:1"],counterevidence_ids:["evidence:counter:1"],evidence_obligations:[],signal_ids:["signal:1"],snapshot_ids:["snapshot:1"],evidence_sha256:d,lineage_sha256:d,score,private_note:"DROP"};
const gap = {opportunity_id:"opportunity:vi-ko:gap",source_language:"vi",target_language:"ko",source_lexical_sense_id:"resource:vi-ko",target_realization:"unavailable",method:"resource_inventory",domain:"general",truth_status:"resource_gap",review_status:"data_repair_required",candidate_only:true,accepted_for_teaching:false,publication_status:"not_published",lexical_evidence_ids:[],usage_evidence_ids:[],counterevidence_ids:[],evidence_obligations:["obligation:acquire"],signal_ids:[],snapshot_ids:[],evidence_sha256:d,lineage_sha256:d,score:{...score,calibration_status:"pair_uncalibrated",rank_eligible:false,route:"data_repair",hard_gates:{...score.hard_gates,resource_complete:false}}};
const listing = HapaDataFoundation.listing({schema_version:"hapa.language.opportunity-list.v1",truth_status:"partial",opportunities:[candidate,gap],candidate_only:true,accepted_for_teaching:false,private_history:"DROP"});
const detail = HapaDataFoundation.detail({schema_version:"hapa.language.opportunity-detail.v1",opportunity:candidate,score,current_decision:null,decision_history:[],marker_receipt:{marker_id:"marker:one",route:"card_candidate_drafting",gate_results:{rights:{passed:true,reason_codes:[]},calibration:{passed:true,reason_codes:[]}},missing_content:[],marking_allowed:true,drafting_allowed:true,reason_codes:[],candidate_only:true,accepted_for_teaching:false,publication_status:"not_published"},candidate_only:true,accepted_for_teaching:false});
const gapDetail = HapaDataFoundation.detail({opportunity:gap,score:gap.score,current_decision:null,decision_history:[],marker_receipt:null,forge:{marking_allowed:false,drafting_allowed:false,route:"data_repair",reason_codes:["reason:resource_gap"]},candidate_only:true,accepted_for_teaching:false});
const unsafe = HapaDataFoundation.detail({opportunity:{...candidate,accepted_for_teaching:true},score,current_decision:null,decision_history:[],marker_receipt:null,candidate_only:true,accepted_for_teaching:true});
process.stdout.write(JSON.stringify({status,currentRefresh,invalidCurrentRefresh,invalidCurrentRefreshMath,listing,detail,gapDetail,
  filterDirection:HapaDataFoundation.filter(listing.opportunities,{source:"en",target:"it",method:"all",domain:"all",status:"all"}).length,
  filterStatus:HapaDataFoundation.filter(listing.opportunities,{source:"all",target:"all",method:"all",domain:"all",status:"resource_gap"}).length,
  candidateGates:HapaDataFoundation.actionGates(detail,"shortlist"),
  gapRepair:HapaDataFoundation.actionGates(gapDetail,"route_data_repair"),
  gapShortlist:HapaDataFoundation.actionGates(gapDetail,"shortlist"),
  unsafeGates:HapaDataFoundation.actionGates(unsafe,"needs_evidence")
}));
'''
        result = subprocess.run(["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual([row["code"] for row in value["status"]["languages"]], ["en", "it", "ja", "zh", "vi", "ko"])
        self.assertTrue(value["status"]["languages"][0]["verified"])
        self.assertEqual(value["status"]["languages"][1]["snapshotState"], "unavailable")
        self.assertEqual(value["status"]["coverage"], {"directionCount": 30, "availableDirections": 20, "resourceGapDirections": 10})
        self.assertEqual(value["status"]["disk"]["immediatelyFreeBytes"], 100)
        self.assertEqual(value["status"]["disk"]["importantUsageAvailableBytes"], 260)
        self.assertEqual(value["status"]["disk"]["estimatedReclaimableBytes"], 160)
        self.assertEqual(value["status"]["disk"]["buildPeakBytes"], 120)
        self.assertEqual(value["status"]["disk"]["untouchedReserveBytes"], 80)
        self.assertEqual(value["status"]["disk"]["receiptDigest"], "a" * 64)
        self.assertEqual(value["status"]["hybrid"]["canonicalStore"], "hapa_language_sqlite")
        self.assertEqual(value["status"]["hybrid"]["elasticsearchStatus"], "ready_unactivated")
        self.assertFalse(value["status"]["hybrid"]["aliasActivationPerformed"])
        self.assertFalse(value["status"]["hybrid"]["acceptedForTeaching"])
        self.assertEqual(value["currentRefresh"]["acquisition"]["verifiedRecords"], 7)
        self.assertEqual(value["currentRefresh"]["capacity"]["receiptState"], "live")
        self.assertEqual(value["currentRefresh"]["snapshots"]["productionCount"], 1)
        self.assertEqual(value["currentRefresh"]["gates"]["build"]["reasonCodes"], ["acquisition_closure_incomplete"])
        self.assertTrue(value["currentRefresh"]["readOnly"])
        self.assertFalse(value["currentRefresh"]["stateMutated"])
        self.assertIsNone(value["invalidCurrentRefresh"])
        self.assertIsNone(value["invalidCurrentRefreshMath"])
        self.assertNotIn("DROP", json.dumps(value, sort_keys=True))
        self.assertEqual(value["filterDirection"], 1)
        self.assertEqual(value["filterStatus"], 1)
        self.assertTrue(value["candidateGates"]["mark"])
        self.assertTrue(value["candidateGates"]["draft"])
        self.assertTrue(value["gapRepair"]["triage"])
        self.assertFalse(value["gapRepair"]["mark"])
        self.assertFalse(value["gapShortlist"]["triage"])
        self.assertFalse(value["unsafeGates"]["triage"])


if __name__ == "__main__":
    unittest.main()
