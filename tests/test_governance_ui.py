import json
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
JS_PATH = ROOT / "web" / "app.js"
CANARY = "HAPA_PRIVATE_CANARY_GOVERNANCE_RAW_LEARNER"


class IdAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, _tag, attrs):
        value = dict(attrs).get("id")
        if value:
            self.ids.append(value)


class GovernanceUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")

    def _section(self, start, end):
        return self.js.split(start, 1)[1].split(end, 1)[0]

    def _run_model_harness(self):
        source = self.js.split("\n(function () {", 1)[0]
        harness = source + r'''
const canary = %s;
const scope = {
  languages: ["ja"], regions: [], communities: ["review-required", "teaching-community"], age_groups: [],
  registers: ["scoped-in-card"], interaction_contexts: ["candidate-lesson"],
  media: ["text"], time: {as_of: "2026-07-15"}
};
const actor = {
  actor_id: "actor:reviewer", declared_roles: ["community_reviewer"],
  declared_authority: {status: "declared_not_verified", review_domain: "linguistic_cultural", scope},
  conflict_disclosures: []
};
const casePayload = {
  review_case: {
    review_case_id: "review-case:1", opened_by: "actor:steward", opened_at: "2026-07-15T12:00:00Z",
    privacy_class: "local_private", export_class: "never", private_learner_record: canary,
    target: {
      kind: "claim", target_id: "hapa://hapa.language/claim/one", target_version: "1.0.0",
      card_id: "C01", origin_actor_id: "actor:origin", snapshot_digest: "a".repeat(64),
      commit_status: "committed_candidate", base_status: "candidate", base_scope: scope,
      base_validation_facets: [], competing_claim_ids: [], raw_attempt: canary
    },
    actions: [{
      action_id: "review-action:1", sequence: 1, occurred_at: "2026-07-15T12:01:00Z", action: "attest",
      actor, scope, facet: "community_attested", reason: "Scoped review", evidence_ids: ["source:one"],
      needed_evidence: [], dissent: {statement: null, competing_claim_ids: []}, resolves_action_ids: [],
      previous_action_id: null, raw_transcript: canary
    }]
  },
  projection: {
    status: "attested_candidate", terminal: false, teaching_accepted: false, serving_excluded: false,
    effective_scope: scope, validation_facets: [], dissent: [], unresolved_decisions: [],
    resolved_decisions: [], teaching_acceptance_scopes: [], authority_status: "declared_not_verified",
    privacy_class: "local_private", export_class: "never", private_evidence: canary
  },
  resume: {expected_version: 2, previous_action_id: "review-action:1", terminal: false}
};
const listing = HapaGovernance.listing({
  review_cases: [casePayload], private_history: canary,
  evidence_registry: {
    authority: "local_registered_references_not_truth_verification",
    sources: [{source_id: "hapa://hapa.language/source/one", license_marker: "license:one", rights_recorded: true, review_domains: ["linguistic_cultural"], raw_media: canary}]
  }
});
const view = HapaGovernance.viewModel({curated_view: {
  view_id: "curated-view:1", card_id: "C01", labels: [{language: "ja", text: "Near and far"}],
  generated_at: "2026-07-15T12:02:00Z", view_authority: "local_curated_projection_not_consensus",
  privacy_class: "local_private", export_class: "never", scope, curator: actor,
  included_claim_ids: ["hapa://hapa.language/claim/one"], dissent_claim_ids: [], excluded_claims: [],
  claim_entries: [{
    claim_id: "hapa://hapa.language/claim/one", target_version: "1.0.0", selection: "included",
    base_claim_digest: "b".repeat(64), effective_scope: scope, status: "attested_candidate",
    teaching_accepted: false, validation_facets: [], dissent: [], unresolved_decisions: [],
    resolved_decisions: [], teaching_acceptance_scopes: [], review_case_id: "review-case:1",
    action_ids: ["review-action:1"], authority_status: "declared_not_verified", raw_attempt: canary
  }], extensions: {}, private_notes: canary
}});
const authority = {
  authorized: true, csrf: "csrf", capabilityPaths: new Set(["/v1/governance/review-cases/actions"]),
  routes: [{method: "GET", path: "/v1/governance/review-cases", status: "available"}]
};
(async () => {
  const command = {review_case_id: "review-case:1", expected_version: 2, action: {action: "attest"}};
  const keyA = await HapaGovernance.key("governance-action", command);
  const keyB = await HapaGovernance.key("governance-action", JSON.parse(JSON.stringify(command)));
  command.expected_version = 3;
  const keyChanged = await HapaGovernance.key("governance-action", command);
  process.stdout.write(JSON.stringify({
    listing, view, keyA, keyB, keyChanged,
    gate: HapaGovernance.mutationReady(authority, "/v1/governance/review-cases/actions", "/v1/governance/review-cases"),
    noCsrf: HapaGovernance.mutationReady({...authority, csrf: null}, "/v1/governance/review-cases/actions", "/v1/governance/review-cases"),
    noRead: HapaGovernance.mutationReady({...authority, routes: []}, "/v1/governance/review-cases/actions", "/v1/governance/review-cases"),
    subset: HapaGovernance.scopeSubset(scope, scope),
    strict: HapaGovernance.scopeStrictSubset({...scope, communities: ["review-required"]}, scope),
    wrongLane: HapaGovernance.actionEvidenceLaneIssue({action: "attest", actor: {declared_authority: {review_domain: "rights"}}}),
    correctLane: HapaGovernance.actionEvidenceLaneIssue({action: "accept_for_teaching", actor: {declared_authority: {review_domain: "linguistic_cultural"}}})
  }));
})().catch((error) => { console.error(error); process.exit(1); });
''' % json.dumps(CANARY)
        result = subprocess.run(
            ["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_separate_resident_route_and_unique_ids_exist(self):
        for token in (
            'href="#review" data-view-link="review"',
            'id="review" data-view="review"',
            'id="governance-review-title"',
            'id="review-case-list" role="listbox"',
            'id="review-detail"',
            'id="review-action-form"',
            'id="review-curation-form"',
            "Evidence Review Studio / Governance workbench",
        ):
            self.assertIn(token, self.html)
        audit = IdAudit()
        audit.feed(self.html)
        duplicates = sorted({value for value in audit.ids if audit.ids.count(value) > 1})
        self.assertEqual(duplicates, [])

    def test_all_seven_actions_and_exact_append_fields_are_present(self):
        for action in (
            "attest", "challenge", "narrow", "defer", "deprecate", "retract", "accept_for_teaching"
        ):
            self.assertIn('value="%s"' % action, self.html)
        command = self._section("function governanceActionCommand()", "function governanceActionIssue")
        for token in (
            "review_case_id:", "expected_version:", "previous_action_id:",
            "declared_roles:", "declared_authority:", 'status: "declared_not_verified"',
            "review_domain:", "conflict_disclosures:", "evidence_ids:",
            "needed_evidence:", "dissent:", "resolves_action_ids:", "extensions:",
        ):
            self.assertIn(token, command)
        self.assertIn("Evidence lane", self.html)
        self.assertNotIn("Review domain", self.html)

    def test_routes_auth_csrf_capability_and_stable_keys_are_required(self):
        for route in (
            "/v1/governance/review-cases",
            "/v1/governance/review-cases/open",
            "/v1/governance/review-cases/actions",
            "/v1/governance/curated-views/project",
        ):
            self.assertIn(route, self.js)
        result = self._run_model_harness()
        self.assertTrue(result["gate"])
        self.assertFalse(result["noCsrf"])
        self.assertFalse(result["noRead"])
        self.assertTrue(result["subset"])
        self.assertTrue(result["strict"])
        self.assertIn("linguistic/cultural Evidence lane", result["wrongLane"])
        self.assertIsNone(result["correctLane"])
        self.assertEqual(result["keyA"], result["keyB"])
        self.assertNotEqual(result["keyA"], result["keyChanged"])
        self.assertTrue(result["keyA"].startswith("governance-action:"))
        self.assertLessEqual(len(result["keyA"]), 128)

    def test_allowlisted_models_exclude_unknown_private_material(self):
        result = self._run_model_harness()
        rendered = json.dumps(result, sort_keys=True)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("raw_attempt", rendered)
        self.assertNotIn("raw_transcript", rendered)
        self.assertNotIn("private_history", rendered)
        case = result["listing"]["cases"][0]
        self.assertEqual(case["resume"]["expectedVersion"], 2)
        self.assertEqual(case["resume"]["previousActionId"], "review-action:1")
        self.assertEqual(case["custody"], {"privacyClass": "local_private", "exportClass": "never"})

    def test_curated_projection_preserves_plural_claim_truth(self):
        result = self._run_model_harness()
        view = result["view"]
        self.assertEqual(view["authority"], "local_curated_projection_not_consensus")
        self.assertEqual(view["privacyClass"], "local_private")
        self.assertEqual(view["exportClass"], "never")
        self.assertEqual(view["entries"][0]["selection"], "included")
        self.assertFalse(view["entries"][0]["teachingAccepted"])
        for phrase in (
            "without declaring consensus", "never rewrites a Claim", "Local projection only",
            "Challenges stay visible", "Teaching acceptance suspended", "No explicit dissent returned",
        ):
            self.assertIn(phrase.lower(), (self.html + self.js).lower())

    def test_stale_terminal_degraded_and_recovery_states_are_explicit(self):
        combined = self.html + "\n" + self.js
        for phrase in (
            "Loading review cases", "No review cases", "Review ledger unavailable",
            "Review ledger unauthorized", "Offline", "Read-only case", "Terminal exact version",
            "Review head changed", "Rebase draft to current head", "Discard draft",
            "Draft rebased", "no saved state is claimed", "retry",
        ):
            self.assertIn(phrase.lower(), combined.lower())
        self.assertIn('error.code === "review_case_exists"', self.js)
        self.assertIn('["stale_version", "stale_review_case"]', self.js)

    def test_keyboard_mobile_motion_forced_colors_and_dom_safety(self):
        for token in (
            '["ArrowDown", "ArrowUp", "Home", "End"]',
            'event.key === "Escape" && governanceVisible',
            'event.ctrlKey || event.metaKey',
            'detail.scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" })',
            'detail.focus({ preventScroll: true })',
        ):
            self.assertIn(token, self.js)
        for token in (
            ".review-console", "grid-template-columns: minmax(235px,.68fr)",
            ".review-master, .review-detail, .review-action-form", "overflow: auto",
            "@media (max-width: 1120px)", "@media (max-width: 860px)",
            "@media (max-width: 620px)", "prefers-reduced-motion: reduce",
            "forced-colors: active", '.review-case-item[aria-selected="true"]',
            "min-height: 42px",
        ):
            self.assertIn(token, self.css)
        for forbidden in (
            "innerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage",
            "indexedDB", "document.cookie",
        ):
            self.assertNotIn(forbidden, self.js)


if __name__ == "__main__":
    unittest.main()
