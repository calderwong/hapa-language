import json
import re
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
JS_PATH = ROOT / "web" / "app.js"
CSS_PATH = ROOT / "web" / "styles.css"
CANARY = "HAPA_PRIVATE_CANARY_CONFLICT_UI_RAW_TRANSCRIPT"


class IdAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, _tag, attrs):
        value = dict(attrs).get("id")
        if value:
            self.ids.append(value)


class ConflictUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")

    def _run_model_harness(self):
        source = self.js.split("\n(function () {", 1)[0]
        harness = source + r'''
const canary = %s;
const d = "a".repeat(64);
const d2 = "b".repeat(64);
const one = {artifact_kind:"claim",artifact_id:"urn:hapa:claim:one",version:"1.0.0",digest:d};
const two = {artifact_kind:"claim",artifact_id:"urn:hapa:claim:two",version:"1.0.0",digest:d2};
const hostile = "<img src=x onerror=globalThis.pwned=true>";
const action = {
  schema_version:"hapa.language.artifact-lineage-action.v1",
  action_id:"urn:hapa:language:lineage-action:one", action:"merge", strategy:"presentation_mvr",
  occurred_at:"2026-07-15T12:00:00Z", actor_ref:{actor_id:"actor:one",key_id:"key:one"},
  card_id:"C01",card_version:"1.0.0",inputs:[one,two],result:null,expected_heads:[one,two],
  scope:{languages:[hostile],regions:[],communities:["community:one"],age_groups:[],registers:[],interaction_contexts:[],media:["text"],time:{start:null,end:null}},
  evidence_refs:[one],governance_ref:null,presentation:{density:"compact",raw_transcript:canary,private_payload:{raw_attempt:canary},arbitrary_nested:{secret:canary}},withdrawal:null,
  compensates_action_id:null,publication:{privacy_class:"public_knowledge",export_class:"public_feed",payload_policy:"receipt_only",acknowledgement_state:"pending"},
  request_digest:d,inverse:{action:"compensate",compensates_action_id:"urn:hapa:language:lineage-action:one",available:true},extensions:{},
  raw_transcript:canary
};
const record = {
  action_id:action.action_id,version:2,custody_state:"local_unacknowledged",action,
  receipt:{schema_version:"hapa.language.artifact-lineage.v1",kind:"artifact_lineage",receipt_id:"urn:hapa:language:lineage-receipt:"+d,origin_key:"key:one",action,tombstone:null,receipt_digest:d},
  public_event_id:"event:one",publication:{state:"local_unacknowledged",acknowledged:false,event_id:"event:one",intent_id:"intent:one",receipt:null},
  private_payload:canary
};
const listing = HapaConflict.listing({
  status:"conflicted",projection_digest:d,
  merge_policy:{knowledge:"set_union_no_last_write_wins",presentation:"multi_value_register_allowlist",epistemic_resolution:"explicit_actions_only"},
  custody_summary:{local_private:1,local_unacknowledged:1,acknowledged:0,peer_observed:2},
  conflict_count:1,conflicts:[{conflict_id:"urn:hapa:language:conflict:"+d,artifact_refs:[one,two],active_heads:[one,two],reasons:["coexisting_epistemic_branches"],settled:false}],
  pending_ref_count:1,quarantine_count:0,available_artifact_refs:[one,two],raw_attempt:canary
});
const detail = HapaConflict.detail({artifact_id:one.artifact_id,projection_digest:d,conflicts:[{conflict_id:"urn:hapa:language:conflict:"+d,artifact_refs:[one,two],active_heads:[one,two],reasons:["coexisting_epistemic_branches"],settled:false}],
  artifacts:[{ref:one,lifecycle:"active",terminal_action_ids:[]}],
  relations:[{action_id:action.action_id,action:"merge",strategy:"presentation_mvr",inputs:[one,two],result:null,scope:action.scope,effective:true,compensated_by:[]}],
  actions:[record],presentation_registers:[{card_id:"C01",card_version:"1.0.0",field:"presentation.density",strategy:"multi_value_register",values:[{value:"compact",action_id:action.action_id,origin_key:"key:one"}],epistemic_resolution:"none"}],
  pending_refs:[{ref:two,roles:["evidence"]}],custody_summary:{local_private:1,local_unacknowledged:1,acknowledged:0,peer_observed:2},private_history:canary});
const compatible = HapaConflict.actionCommand({action:"compatible_merge",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one,two],result:null,scope:null,evidence_refs:[],governance_ref:null,presentation:{density:"compact"},expected_projection_digest:d});
const validPresentationRecord = HapaConflict.record({...record,action:{...action,presentation:{density:"compact"}}});
const exactScope = (language) => ({languages:[language],regions:[],communities:[],age_groups:[],registers:[],interaction_contexts:[],media:[],time:{start:null,end:null}});
const astral256 = "😀".repeat(256);
const astral257 = "😀".repeat(257);
const astralValid = HapaConflict.actionCommand({action:"compatible_merge",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one,two],result:null,scope:exactScope(astral256),evidence_refs:[],governance_ref:null,presentation:{density:"compact"},expected_projection_digest:d});
const astralInvalid = HapaConflict.actionCommand({action:"compatible_merge",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one,two],result:null,scope:exactScope(astral257),evidence_refs:[],governance_ref:null,presentation:{density:"compact"},expected_projection_digest:d});
const invalidPresentation = HapaConflict.actionCommand({action:"compatible_merge",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one,two],result:null,scope:null,evidence_refs:[],governance_ref:null,presentation:{density:"authoritative"},expected_projection_digest:d});
const unsupportedWithdraw = HapaConflict.actionCommand({action:"withdraw",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one],result:null,evidence_refs:[],expected_projection_digest:d});
const unsupportedCompensate = HapaConflict.actionCommand({action:"compensate",actor_id:"actor:one",card_id:"C01",card_version:"1.0.0",inputs:[one],result:null,evidence_refs:[],expected_projection_digest:d});
const publication = HapaConflict.publicationCommand({action_id:action.action_id,expected_version:2,mode:"push"});
const trust = HapaConflict.trustCommand({key_id:"key:one",state:"trusted",reason_code:"verified_out_of_band",expected_version:0});
const routes = [{method:"GET",path:"/v1/lineage/conflicts",status:"available"},{method:"GET",path:"/v1/lineage/conflicts/{artifact_id}",status:"available"}];
const authority = {authorized:true,csrf:"csrf",capabilityPaths:new Set(["/v1/lineage/actions"]),routes};
(async () => {
  const keyA = await HapaConflict.key("lineage-action",compatible);
  const keyB = await HapaConflict.key("lineage-action",JSON.parse(JSON.stringify(compatible)));
  process.stdout.write(JSON.stringify({listing,detail,compatible,validPresentationRecord,astralValid,astralInvalid,invalidPresentation,unsupportedWithdraw,unsupportedCompensate,publication,trust,keyA,keyB,
    gate:HapaConflict.mutationReady(authority,"/v1/lineage/actions","/v1/lineage/conflicts"),
    noCsrf:HapaConflict.mutationReady({...authority,csrf:null},"/v1/lineage/actions","/v1/lineage/conflicts"),
    detailRoute:HapaConflict.routeAvailable(routes,"GET","/v1/lineage/conflicts/"+encodeURIComponent(one.artifact_id)),
    labels:[HapaConflict.custodyLabel("local_private"),HapaConflict.custodyLabel("local_unacknowledged"),HapaConflict.custodyLabel("acknowledged")]}));
})().catch((error) => { console.error(error); process.exit(1); });
''' % json.dumps(CANARY)
        result = subprocess.run(["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_resident_route_ids_and_exact_supported_actions(self):
        for token in (
            'href="#conflicts" data-view-link="conflicts"',
            'id="conflicts" data-view="conflicts"',
            'id="conflict-list" role="listbox"',
            'id="conflict-detail" tabindex="-1"',
            'id="conflict-action-form"',
            'id="conflict-publish-submit"',
            'id="conflict-trust-submit"',
            'id="conflict-ref-search"',
            'id="conflict-ref-catalog" role="list"',
        ):
            self.assertIn(token, self.html)
        options = re.findall(r'<option value="([a-z_]+)">', self.html.split('id="conflict-action-kind"', 1)[1].split("</select>", 1)[0])
        self.assertEqual(options, ["fork", "cite", "compatible_merge", "supersede", "retract"])
        self.assertNotIn('value="withdraw"', self.html)
        self.assertNotIn('value="compensate"', self.html)
        audit = IdAudit()
        audit.feed(self.html)
        self.assertEqual(sorted({value for value in audit.ids if audit.ids.count(value) > 1}), [])

    def test_exact_route_and_command_contracts_are_present(self):
        for route in (
            "/v1/lineage/conflicts", "/v1/lineage/actions", "/v1/lineage/publish", "/v1/lineage/trust"
        ):
            self.assertIn(route, self.js)
        result = self._run_model_harness()
        self.assertEqual(result["compatible"]["schema_version"], "hapa.language.lineage-action-command.v1")
        self.assertEqual(result["compatible"]["action"], "compatible_merge")
        self.assertEqual(result["compatible"]["presentation"], {"density": "compact"})
        self.assertEqual(result["validPresentationRecord"]["action"]["presentation"], {"density": "compact"})
        self.assertEqual(result["astralValid"]["scope"]["languages"], ["😀" * 256])
        self.assertIsNone(result["astralInvalid"])
        self.assertIsNone(result["invalidPresentation"])
        self.assertIsNone(result["compatible"]["result"])
        self.assertIsNone(result["unsupportedWithdraw"])
        self.assertIsNone(result["unsupportedCompensate"])
        self.assertEqual(result["publication"], {
            "action_id": "urn:hapa:language:lineage-action:one", "expected_version": 2,
            "mode": "push", "audience": "public", "license": "CC-BY-4.0", "identity_mode": "signed_origin"
        })
        self.assertEqual(result["trust"], {"key_id": "key:one", "state": "trusted", "reason_code": "verified_out_of_band", "expected_version": 0})

    def test_models_preserve_plural_branches_and_display_only_merge(self):
        result = self._run_model_harness()
        listing = result["listing"]
        detail = result["detail"]
        self.assertEqual(listing["mergePolicy"]["knowledge"], "set_union_no_last_write_wins")
        self.assertEqual(len(listing["conflicts"][0]["activeHeads"]), 2)
        self.assertFalse(listing["conflicts"][0]["settled"])
        self.assertEqual(detail["presentationRegisters"][0]["epistemicResolution"], "none")
        self.assertEqual(detail["relations"][0]["strategy"], "presentation_mvr")
        self.assertEqual(detail["actions"][0]["action"]["inverse"]["action"], "compensate")

    def test_allowlisted_models_drop_unknown_private_material_and_keep_hostile_text_inert(self):
        result = self._run_model_harness()
        rendered = json.dumps(result, sort_keys=True)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("raw_transcript", rendered)
        self.assertNotIn("private_payload", rendered)
        self.assertNotIn("arbitrary_nested", rendered)
        self.assertIsNone(result["detail"]["actions"][0]["action"]["presentation"])
        self.assertEqual(len(result["listing"]["availableArtifactRefs"]), 2)
        hostile = "<img src=x onerror=globalThis.pwned=true>"
        self.assertEqual(result["detail"]["actions"][0]["action"]["actionScope"]["languages"], [hostile])
        self.assertNotIn("innerHTML", self.js)
        self.assertNotIn("insertAdjacentHTML", self.js)
        self.assertIn("textContent", self.js)

    def test_auth_csrf_capability_detail_template_and_keys_are_enforced(self):
        result = self._run_model_harness()
        self.assertTrue(result["gate"])
        self.assertFalse(result["noCsrf"])
        self.assertTrue(result["detailRoute"])
        self.assertEqual(result["keyA"], result["keyB"])
        self.assertRegex(result["keyA"], r"^lineage-action:[0-9a-f]{64}$")

    def test_custody_language_never_conflates_queue_with_acknowledgement(self):
        result = self._run_model_harness()
        self.assertIn("Local private", result["labels"][0])
        self.assertIn("Local unacknowledged", result["labels"][1])
        self.assertIn("Acknowledged", result["labels"][2])
        self.assertNotIn("published", " ".join(result["labels"]).lower())
        combined = (self.html + self.js).lower()
        for phrase in (
            "local_private", "local_unacknowledged", "acknowledged",
            "intent is not acknowledgement", "exact immutable feed receipt"
        ):
            self.assertIn(phrase, combined)

    def test_push_requires_resident_hypercore_capability_not_browser_online_state(self):
        self.assertIn('<option value="push" disabled>', self.html)
        self.assertIn("capabilities.lineage_workbench.push_available === true", self.js)
        self.assertIn('mode !== "push" || state.conflictPushAvailable', self.js)
        self.assertIn('command.mode === "push" && !state.conflictPushAvailable', self.js)
        publish_segment = self.js[
            self.js.index("function updateConflictPublishState"):
            self.js.index("function renderConflictTrustRegistry")
        ]
        self.assertNotIn("navigator.onLine", publish_segment)
        self.assertIn("resident did not advertise a live Hypercore acknowledgement path", self.js)

    def test_committed_reference_catalog_bootstraps_first_action_without_weakening_exact_refs(self):
        result = self._run_model_harness()
        refs = result["listing"]["availableArtifactRefs"]
        self.assertEqual([(item["kind"], item["id"], item["version"], len(item["digest"])) for item in refs], [
            ("claim", "urn:hapa:claim:one", "1.0.0", 64),
            ("claim", "urn:hapa:claim:two", "1.0.0", 64),
        ])
        self.assertIn("availableArtifactRefs: refs(source.available_artifact_refs, 512)", self.js)
        self.assertIn('ref.kind + " | " + ref.id + " | "', self.js)
        self.assertIn("service’s Card-closure, evidence, lifecycle, or current-head checks", self.html)
        self.assertIn('ref.kind === "card_manifest" ? "Use Card + input" : "Add input"', self.js)

    def test_truth_boundaries_source_heads_receipts_inverse_and_history_are_visible(self):
        combined = (self.html + self.js).lower()
        for phrase in (
            "no last-write-wins", "concurrent cultural claims", "active source heads",
            "citations, evidence & governance", "supersession", "retraction",
            "provenance", "receipt digest", "inverse available", "history remains",
            "technical key trust", "not cultural authority", "epistemic_resolution none"
        ):
            self.assertIn(phrase, combined)

    def test_loading_empty_error_unauthorized_offline_partial_and_stale_states_exist(self):
        combined = (self.html + self.js).lower()
        for phrase in (
            "loading lineage conflicts", "no lineage records", "conflict ledger unavailable",
            "conflict ledger unauthorized", "offline", "partial lineage workbench",
            "projection head changed", "rebase draft to current heads", "discard draft",
            "no lineage state was inferred"
        ):
            self.assertIn(phrase, combined)

    def test_keyboard_focus_and_bounded_forms_are_explicit(self):
        for token in (
            '["ArrowDown", "ArrowUp", "Home", "End"]',
            'event.key === "Escape" && conflictVisible',
            'byId("conflict-action-form").requestSubmit()',
            'detailNode.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" })',
        ):
            self.assertIn(token, self.js)
        for identifier in (
            "conflict-actor-id", "conflict-card-id", "conflict-card-version",
            "conflict-input-refs", "conflict-result-ref", "conflict-evidence-refs",
            "conflict-trust-key", "conflict-trust-reason"
        ):
            tag = re.search(r'<(?:input|textarea)[^>]+id="%s"[^>]*>' % identifier, self.html).group(0)
            self.assertIn("maxlength=", tag)

    def test_mobile_reduced_motion_and_forced_colors_cover_workbench(self):
        self.assertIn("@media (max-width: 620px)", self.css)
        mobile = self.css[self.css.index("@media (max-width: 620px)"):]
        self.assertIn(".conflict-policy-grid", mobile)
        self.assertIn(".conflict-submit-bar", mobile)
        reduced = self.css[self.css.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn(".conflict-list-item", reduced)
        forced = self.css[self.css.index("@media (forced-colors: active)"):]
        for selector in (".conflict-policy-card", ".conflict-list-item", ".conflict-record", ".conflict-stale-gate"):
            self.assertIn(selector, forced)


if __name__ == "__main__":
    unittest.main()
