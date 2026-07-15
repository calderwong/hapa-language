import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
JS_PATH = ROOT / "web" / "app.js"


class ContributionStudioUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")

    def _js_section(self, start, end):
        return self.js.split(start, 1)[1].split(end, 1)[0]

    def _run_harness(self):
        boot = self.js.rfind("  bindNavigation();")
        self.assertGreater(boot, 0)
        instrumented = self.js[:boot] + r'''
  globalThis.__contributionTest = {
    canonical: canonicalContributionJson,
    key: contributionIdempotencyKey,
    privacy: (value) => contributionPrivacyIssues(value),
    gate: (paths, routes, csrf, authorized, withCard) => {
      state.capabilityPaths = new Set(paths);
      state.routeInventory = routes;
      state.csrf = csrf;
      state.authorized = authorized;
      state.selectedBundle = withCard ? {card: {candidate_code: "CARD-TEST"}} : null;
      state.cards = [];
      state.selectedIndex = -1;
      return contributionStudioReady();
    }
  };
}());
const base = {
  card_id: "CARD-TEST",
  author_id: "contributor:river",
  proposal: {
    schema_version: "hapa.language.contribution-proposal.v1",
    kind: "correction",
    status: "candidate_proposal",
    statement: "A scoped candidate",
    claim: {subject_id: "card:test", relation: "corrects", object: {kind: "statement", id: null, value: "A scoped candidate"}},
    scope: {languages: ["English"], regions: [], communities: [], age_groups: [], registers: [], interaction_contexts: [], media: [], time: {from: null, to: null}},
    evidence: {references: ["claim:1"], source_ids: ["source:1"], note: ""},
    rights: {license: "CC-BY-4.0", rights_note: "Owned", consent_note: ""},
    confidence: {value: .55, basis: "Two sources", uncertainty: "Small sample"},
    dissent: {note: "Competing interpretation remains", competes_with: ["claim:2"]},
    authority_boundary: "independent_review_required",
    extensions: {community_review: {requested: true}}
  },
  scope: {languages: ["English"], regions: [], communities: [], age_groups: [], registers: [], interaction_contexts: [], media: [], time: {from: null, to: null}},
  source_ids: ["source:1"],
  license: "CC-BY-4.0"
};
(async () => {
  const reconstructed = JSON.parse(JSON.stringify(base));
  const changed = JSON.parse(JSON.stringify(base));
  changed.proposal.statement = "A changed candidate";
  const serializedA = __contributionTest.canonical(base);
  const serializedB = __contributionTest.canonical(reconstructed);
  const serializedChanged = __contributionTest.canonical(changed);
  const keyA = await __contributionTest.key(serializedA);
  const keyB = await __contributionTest.key(serializedB);
  const keyChanged = await __contributionTest.key(serializedChanged);
  const routes = [{method: "GET", path: "/v1/contributions", status: "available"}];
  const paths = ["/v1/contributions/propose"];
  const gate = {
    complete: __contributionTest.gate(paths, routes, "csrf", true, true),
    missingPost: __contributionTest.gate([], routes, "csrf", true, true),
    missingGet: __contributionTest.gate(paths, [], "csrf", true, true),
    noCsrf: __contributionTest.gate(paths, routes, null, true, true),
    unauthorized: __contributionTest.gate(paths, routes, "csrf", false, true),
    noCard: __contributionTest.gate(paths, routes, "csrf", true, false)
  };
  const privacy = {
    clean: __contributionTest.privacy(base),
    nestedKey: __contributionTest.privacy({extensions: {raw_transcript: "secret"}}),
    nestedCamelKey: __contributionTest.privacy({extensions: {cameraRecording: "opaque"}}),
    sessionKey: __contributionTest.privacy({extensions: {session_id: "opaque"}}),
    privateId: __contributionTest.privacy({statement: "lesson:private-123"}),
    canary: __contributionTest.privacy({statement: "HAPA_PRIVATE_CANARY_ALPHA"}),
    promotion: __contributionTest.privacy({statement: "accepted_for_teaching"})
  };
  process.stdout.write(JSON.stringify({serializedA, serializedB, serializedChanged, keyA, keyB, keyChanged, gate, privacy}));
})().catch((error) => { console.error(error); process.exit(1); });
'''
        result = subprocess.run(
            ["node"],
            input=instrumented,
            text=True,
            capture_output=True,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_complete_proposal_surface_and_card_context_exist(self):
        for node_id in (
            "contribution-context", "contribution-card-id", "contribution-kind", "contribution-author",
            "contribution-statement", "contribution-subject", "contribution-relation",
            "contribution-object-kind", "contribution-object-id", "contribution-object-value",
            "contribution-languages", "contribution-communities", "contribution-regions",
            "contribution-age-groups", "contribution-registers", "contribution-interaction-contexts",
            "contribution-media", "contribution-time-from", "contribution-time-to",
            "contribution-evidence-refs", "contribution-source-ids", "contribution-evidence-note",
            "contribution-license", "contribution-rights-note", "contribution-consent-note",
            "contribution-confidence", "contribution-confidence-basis", "contribution-uncertainty",
            "contribution-dissent", "contribution-competes-with", "contribution-extensions",
            "contribution-privacy-warning", "contribution-ledger-state", "contribution-list",
            "contribution-receipt",
        ):
            self.assertIn('id="%s"' % node_id, self.html)
        for kind in ("example", "correction", "disagreement", "source", "evidence", "graph", "card_mechanic"):
            self.assertIn('value="%s"' % kind, self.html)

    def test_payload_is_nested_scoped_and_never_drawn_from_lesson_answers(self):
        command = self._js_section("function contributionCommand()", "function contributionPrivacyIssues")
        for token in (
            'schema_version: "hapa.language.contribution-proposal.v1"', "proposal:", "claim:",
            "subject_id:", "relation:", "object:", "scope,", "evidence:", "rights:",
            "confidence:", "uncertainty:", "dissent:", "competes_with:",
            'status: "candidate_proposal"', 'authority_boundary: "independent_review_required"',
            "extensions: contributionExtensions()", "source_ids: sourceIds", "license",
        ):
            self.assertIn(token, command)
        self.assertNotIn("state.lesson", command)
        self.assertNotIn("FormData", command)
        self.assertNotIn("file", command.lower())

    def test_stable_exact_replay_key_and_payload_change_detection(self):
        result = self._run_harness()
        self.assertEqual(result["serializedA"], result["serializedB"])
        self.assertEqual(result["keyA"], result["keyB"])
        self.assertNotEqual(result["serializedA"], result["serializedChanged"])
        self.assertNotEqual(result["keyA"], result["keyChanged"])
        self.assertTrue(result["keyA"].startswith("contribution-propose:"))
        self.assertLessEqual(len(result["keyA"]), 128)
        submit = self._js_section("async function submitContribution()", "function truthFlags")
        self.assertIn("body: serialized", submit)
        self.assertIn('"Idempotency-Key": key', submit)
        self.assertIn("receipt.idempotent", submit)

    def test_auth_capability_csrf_get_and_selected_card_are_all_required(self):
        gate = self._run_harness()["gate"]
        self.assertTrue(gate["complete"])
        for name in ("missingPost", "missingGet", "noCsrf", "unauthorized", "noCard"):
            self.assertFalse(gate[name], name)
        readiness = self._js_section("function contributionStudioReady()", "function setContributionSubmitState")
        self.assertIn("state.authorized && state.csrf", readiness)
        self.assertIn("ROUTES.contributionPropose", readiness)
        self.assertIn('advertisedRoute("GET", ROUTES.contributions)', readiness)
        self.assertIn("Read-only ledger available", self.js)

    def test_recursive_privacy_gate_blocks_keys_ids_canaries_and_promotion(self):
        privacy = self._run_harness()["privacy"]
        self.assertEqual(privacy["clean"], [])
        for name in ("nestedKey", "nestedCamelKey", "sessionKey", "privateId", "canary", "promotion"):
            self.assertTrue(privacy[name], name)
        for private_key in ("raw_transcript", "recording_bytes", "learner_id", "private_notes", "voiceprint"):
            self.assertIn('"%s"' % private_key, self.js)
        self.assertNotIn('type="file"', self.html)
        self.assertIn("Private keys and private-material patterns are blocked recursively", self.html)

    def test_ledger_has_honest_states_and_receipt_inspection(self):
        for copy in (
            "Loading proposals", "No candidate proposals", "Proposal ledger unavailable",
            "Contribution ledger unauthorized", "Replay confirmed", "First write acknowledged",
            "Not available in list response", "Independent review required",
        ):
            self.assertIn(copy.lower(), (self.html + self.js).lower())
        for field in ("Contribution ID", "Status", "Candidate marker", "Teaching authority", "Version", "Attribution", "License", "Created", "Event ID", "Digest", "Operation", "Partition"):
            self.assertIn(field, self.js)
        self.assertIn('role="listbox"', self.html)
        self.assertIn('button.setAttribute("role", "option")', self.js)

    def test_candidate_only_authority_and_credit_copy_is_explicit(self):
        combined = self.html + "\n" + self.js
        for copy in (
            "never edits the Card, publishes knowledge, or grants teaching authority",
            "public attribution",
            "private candidate until independent review",
            "Evidence Review Studio is a separate authority",
            "does not edit a Card, publish knowledge, or grant teaching authority",
        ):
            self.assertIn(copy.lower(), combined.lower())

    def test_keyboard_responsive_scroll_lanes_and_browser_ephemerality(self):
        self.assertIn('event.ctrlKey || event.metaKey', self.js)
        self.assertIn('event.key === "Enter"', self.js)
        self.assertIn('event.key === "Escape" && contributionVisible', self.js)
        for key in ("ArrowDown", "ArrowUp", "Home", "End"):
            self.assertIn('"%s"' % key, self.js)
        self.assertRegex(self.css, r"\.contribution-console\s*\{[^}]*grid-template-columns:[^}]*minmax\(420px")
        self.assertRegex(self.css, r"\.contribution-context, \.contribution-form, \.contribution-ledger\s*\{[^}]*overflow:\s*auto")
        self.assertIn("@media (max-width: 860px)", self.css)
        self.assertIn("@media (max-width: 620px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)
        for forbidden in ("innerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage", "indexedDB", "document.cookie"):
            self.assertNotIn(forbidden, self.js)


if __name__ == "__main__":
    unittest.main()
