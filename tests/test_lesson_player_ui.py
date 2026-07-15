import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
JS_PATH = ROOT / "web" / "app.js"

PHASES = (
    "scene_elicitation",
    "transfer_detection",
    "contrast_construal",
    "forms",
    "residual",
    "production",
    "teach_back",
    "contribution_invitation",
    "delayed_review_handoff",
)
DIMENSIONS = ("recognition", "production", "interpretation", "confidence")
MUTATION_ROUTES = (
    "/v1/lessons/start",
    "/v1/lessons/step",
    "/v1/practice",
    "/v1/lessons/complete",
)


class LessonPlayerUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")

    def _js_section(self, start, end):
        return self.js.split(start, 1)[1].split(end, 1)[0]

    def _run_lesson_harness(self):
        boot = self.js.rfind("  bindNavigation();")
        self.assertGreater(boot, 0)
        instrumented = self.js[:boot] + r'''
  globalThis.__lessonTest = {
    key: deterministicLessonKey,
    payload: (server, answers) => {
      state.lesson = createLessonSession(server, { card: {} }, { expected_version: server.version });
      state.lesson.answers = answers;
      return { mastery: practiceMastery(), evidence: privatePracticeEvidence() };
    },
    bundle: (paths, csrf, authorized) => {
      state.capabilityPaths = new Set(paths);
      state.csrf = csrf;
      state.authorized = authorized;
      return lessonMutationBundleReady();
    }
  };
}());
const phases = %s;
const dimensions = {
  recognition: {latest_value: 1, latest_evidence_strength: .25, latest_source: "self_report", latest_stage_id: "contrast_construal"},
  production: {latest_value: .5, latest_evidence_strength: .25, latest_source: "self_report", latest_stage_id: "production"},
  interpretation: {latest_value: 0, latest_evidence_strength: .25, latest_source: "self_report", latest_stage_id: "residual"},
  confidence: {latest_value: .5, latest_evidence_strength: .25, latest_source: "self_report", latest_stage_id: "production"}
};
const server = {
  lesson_id: "lesson:resumed-stable-id",
  version: 10,
  status: "active",
  sequence: phases,
  step_index: phases.length,
  dimensions,
  stage_trace: phases.map((stage_id, stage_index) => ({
    stage_id,
    stage_index,
    outcome: stage_index === 1 ? "skipped" : "observed",
    response_language: stage_index === 0 ? "und" : null
  }))
};
(async () => {
  const first = __lessonTest.payload(server, {scene: "PRIVATE_CANARY_ALPHA", ratings: {}});
  const reconstructed = __lessonTest.payload(JSON.parse(JSON.stringify(server)), {scene: "PRIVATE_CANARY_BETA", ratings: {}});
  const keyA = await __lessonTest.key("lesson-practice", server.lesson_id);
  const keyB = await __lessonTest.key("lesson-practice", JSON.parse(JSON.stringify(server)).lesson_id);
  const keyOther = await __lessonTest.key("lesson-practice", "lesson:different-id");
  const routes = %s;
  const missing = routes.map((_route, index) => __lessonTest.bundle(routes.filter((_item, itemIndex) => itemIndex !== index), "csrf", true));
  const capability = {
    complete: __lessonTest.bundle(routes, "csrf", true),
    missing,
    noCsrf: __lessonTest.bundle(routes, null, true),
    unauthorized: __lessonTest.bundle(routes, "csrf", false)
  };
  process.stdout.write(JSON.stringify({first, reconstructed, keyA, keyB, keyOther, capability}));
})().catch((error) => { console.error(error); process.exit(1); });
''' % (json.dumps(list(PHASES)), json.dumps(list(MUTATION_ROUTES)))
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

    def test_nine_fixed_phases_are_visible_and_canonical(self):
        for phase in PHASES:
            self.assertIn('data-lesson-phase="%s"' % phase, self.html)
            self.assertIn('key: "%s"' % phase, self.js)
        self.assertIn('max="9"', self.html)
        self.assertIn("LESSON_PHASES.length", self.js)

    def test_four_dimensions_remain_separate(self):
        for dimension in DIMENSIONS:
            self.assertIn('id="lesson-evidence-%s"' % dimension, self.html)
            self.assertIn('"%s"' % dimension, self.js)
        self.assertIn("Confidence is recorded separately", self.js)
        self.assertIn("mastery_claimed: false", self.js)

    def test_checkpoint_contract_uses_bounded_observations_and_versions(self):
        for route in MUTATION_ROUTES:
            self.assertIn(route, self.js)
        checkpoint = self._js_section("async function recordLessonCheckpoint()", "function practiceMastery()")
        self.assertIn("expected_version: server.version", checkpoint)
        self.assertIn("observation: codedLessonObservation(nextStep)", checkpoint)
        self.assertNotIn("answers.scene", checkpoint)
        self.assertNotIn("answers.production", checkpoint)
        self.assertIn('outcome: "observed"', self.js)
        self.assertIn('response_language = "und"', self.js)

    def test_resumed_completion_replays_one_deterministic_private_practice(self):
        payload = self._run_lesson_harness()
        self.assertEqual(payload["keyA"], payload["keyB"])
        self.assertNotEqual(payload["keyA"], payload["keyOther"])
        self.assertLessEqual(len(payload["keyA"]), 128)
        self.assertEqual(payload["first"], payload["reconstructed"])
        self.assertNotIn("PRIVATE_CANARY", json.dumps(payload))
        self.assertFalse(payload["first"]["evidence"]["raw_content_stored"])
        self.assertEqual(payload["first"]["evidence"]["stage_count"], 9)
        self.assertEqual(set(payload["first"]["mastery"]), set(DIMENSIONS))
        session = self._js_section("function createLessonSession", "function lessonMutationRoutesAdvertised")
        self.assertIn("practiceKey: null", session)
        self.assertIn("completeKey: null", session)
        completion = self._js_section("async function completeLesson()", "async function advanceLesson()")
        self.assertIn('deterministicLessonKey("lesson-practice", lesson.server.lesson_id)', completion)
        self.assertIn('deterministicLessonKey("lesson-complete", lesson.server.lesson_id)', completion)

    def test_full_mutation_bundle_and_fresh_csrf_are_required(self):
        payload = self._run_lesson_harness()["capability"]
        self.assertTrue(payload["complete"])
        self.assertEqual(payload["missing"], [False, False, False, False])
        self.assertFalse(payload["noCsrf"])
        self.assertFalse(payload["unauthorized"])
        readiness = self._js_section("function lessonMutationRoutesAdvertised", "function lessonCapabilityBlockMessage")
        self.assertIn("LESSON_MUTATION_ROUTES.every", readiness)
        self.assertIn("state.authorized && state.csrf", readiness)
        self.assertIn("Read-only checkpoint recovered", self.js)
        self.assertIn("relaunch or reconnect", self.js.lower())

    def test_raw_page_entries_never_enter_practice_payload(self):
        mastery = self._js_section("function practiceMastery()", "function privatePracticeEvidence()")
        evidence = self._js_section("function privatePracticeEvidence()", "async function completeLesson()")
        self.assertIn("state.lesson.server", mastery)
        self.assertNotIn("state.lesson.answers", mastery)
        self.assertIn("state.lesson.server.stage_trace", evidence)
        self.assertNotIn("state.lesson.answers", evidence)
        self.assertIn("raw_content_stored: false", evidence)
        self.assertIn("Raw typed entries stay only in this open page and are never sent", self.html)

    def test_resume_conflict_and_review_handoff_use_returned_server_truth(self):
        self.assertIn('lessons: "/v1/lessons/"', self.js)
        self.assertIn('id="lesson-resume-form"', self.html)
        self.assertIn("stale_version", self.js)
        self.assertIn("lesson_step_mismatch", self.js)
        self.assertIn("resumeLessonById", self.js)
        self.assertIn("server.review_due_at", self.js)
        self.assertIn("time.dateTime = due", self.js)
        self.assertIn("exact due time appears only after", self.js)

    def test_non_english_and_non_text_paths_are_complete(self):
        for copy in (
            "English is never required",
            "This page does not require English",
            "Attempted without transcript",
            "Taught back without transcript",
            "sign, gesture",
        ):
            self.assertIn(copy, self.html + self.js)
        self.assertIn('response_language_requirement: "none"', self.js)

    def test_contribution_is_a_separate_intent_only_path(self):
        contribution = self._js_section("function renderContributionPhase", "function formatReviewDate")
        self.assertIn("records intent only", contribution)
        self.assertIn("Nothing in this lesson becomes public content", contribution)
        self.assertNotIn("performAction", contribution)
        self.assertNotIn("proposal", self._js_section("function codedLessonObservation", "function setLessonBusy"))
        self.assertIn('"effect": "none_candidate_proposal_not_created"', (ROOT / "hapa_language" / "domain" / "lessons.py").read_text(encoding="utf-8"))

    def test_keyboard_responsive_and_action_rail_regressions(self):
        for key in ('event.altKey && event.key === "ArrowLeft"', 'event.altKey && event.key === "ArrowRight"', 'event.key === "Enter"'):
            self.assertIn(key, self.js)
        self.assertIn("@media (max-width: 860px)", self.css)
        self.assertIn("@media (max-width: 620px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)
        self.assertIn(".lesson-stage-content { min-height: 0", self.css)
        self.assertIn("overflow: auto; scroll-padding-block", self.css)
        self.assertIn(".lesson-stage-actions { position: relative", self.css)

    def test_browser_state_is_ephemeral_and_csp_safe(self):
        for forbidden in ("innerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage", "indexedDB", "document.cookie"):
            self.assertNotIn(forbidden, self.js)
        self.assertIn("history.replaceState", self.js)
        self.assertIn('credentials: "same-origin"', self.js)


if __name__ == "__main__":
    unittest.main()
