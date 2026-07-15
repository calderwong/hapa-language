import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
APP_PATH = ROOT / "web" / "app.js"
CANARY = "HAPA_PRIVATE_CANARY_PORTFOLIO_RAW_ATTEMPT"


class PortfolioUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.app = APP_PATH.read_text(encoding="utf-8")
        cls.portfolio = cls.app.split("\n(function () {", 1)[0]

    def _run_model_harness(self):
        harness = r'''
global.window = global;
global.navigator = {language: "en"};
const browserSource = require("fs").readFileSync("web/app.js", "utf8");
eval(browserSource.slice(0, browserSource.indexOf("\n(function () {")));
const canary = %s;
const summary = (value, strength, uncertainty, count, source, stage) => ({
  observation_count: count,
  evidence_weighted_value: value,
  mean_evidence_strength: strength,
  mean_uncertainty: uncertainty,
  uncertainty_range: [Math.max(0, uncertainty - .1), Math.min(1, uncertainty + .1)],
  evidence_sources: [source],
  evidence_ids: ["practice:safe"],
  latest: {
    evidence_id: "practice:safe",
    value,
    evidence_strength: strength,
    evidence_source: source,
    uncertainty,
    source_stage: stage,
    mastery_claimed: false,
    raw_attempt: canary
  },
  mastery_claimed: false,
  private_evidence: {raw_transcript: canary}
});
const progress = {
  progress: {
    truth_state: "private_observation_not_pedagogical_proof",
    practice_events: 2,
    private_evidence: {raw_transcript: canary},
    character_sheet: {
      schema_version: "hapa.language.character-sheet.v1",
      dimensions: {},
      cards: {
        C01: {
          recognition: summary(.75, .6, .3, 2, "learner_action", "novel_application"),
          confidence: summary(.8, .25, .2, 1, "self_report", "confidence"),
          retention: summary(.55, .7, .35, 1, "delayed_recall", "delayed_recall")
        }
      },
      learning_credit: {
        total: 4.2,
        accepted_receipts: 1,
        ignored_receipts: 1,
        reversals: 0,
        reversible: true,
        evidence_derived: true,
        independent_verification: false,
        pedagogical_proof: false
      },
      trajectory: {observed_stages: ["novel_application", "delayed_recall"], coverage: 2 / 9},
      raw_attempt: canary
    }
  }
};
const cards = [
  {candidate_code: "C01", labels: [{language: "ja", text: "Near, there, and over there"}], languages: ["ja", "ko"], private_notes: canary},
  {candidate_code: "C02", labels: [{language: "it", text: "Containment and support"}], languages: ["it"]}
];
const reviews = {
  reviews: [
    {candidate_code: "C01", due_at: "2026-07-14T12:00:00Z", completion_quality: "completed_with_evidence_gaps", dimensions: ["recognition", "production", canary], raw_attempt: canary},
    {candidate_code: "C02", due_at: canary, completion_quality: "completed_with_evidence", dimensions: ["confidence"]}
  ]
};
const model = HapaPortfolio.build(progress, cards, reviews);
const japanese = HapaPortfolio.aggregate(model.concepts.filter((concept) => concept.languages.includes("ja")));
const due = HapaPortfolio.reviewReason(model.reviews[0], Date.parse("2026-07-15T12:00:00Z"));
const invalid = HapaPortfolio.reviewReason(model.reviews[1], Date.parse("2026-07-15T12:00:00Z"));
const confidenceTruth = HapaPortfolio.evidenceTruth(model.concepts[0].dimensions.confidence);
process.stdout.write(JSON.stringify({model, japanese, due, invalid, confidenceTruth}));
''' % json.dumps(CANARY)
        result = subprocess.run(
            ["node"],
            input=harness,
            text=True,
            capture_output=True,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_character_sheet_is_a_resident_evidence_portfolio(self):
        for token in (
            "portfolio-language-filter",
            "portfolio-concept-list",
            "portfolio-dossier",
            "portfolio-evidence-matrix",
            "portfolio-retention-panel",
            "review-queue-list",
            "portfolio-ledger",
            "Private learner projection",
            "Your concepts, with the uncertainty left in",
            "Why each review is due",
        ):
            self.assertIn(token, self.html)
        self.assertIn('role="list"', self.html)
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('tabindex="-1"', self.html)
        self.assertIn("/docs/CONCEPT_PORTFOLIO.md", self.html)
        self.assertIn('src="app.js"', self.html)

    def test_projection_is_per_language_without_inventing_language_specific_mastery(self):
        result = self._run_model_harness()
        model = result["model"]
        languages = {item["code"]: item for item in model["languages"]}
        self.assertEqual(set(languages), {"it", "ja", "ko"})
        self.assertEqual(languages["ja"]["observedConceptCount"], 1)
        self.assertEqual(languages["ko"]["observedConceptCount"], 1)
        self.assertEqual(model["concepts"][0]["languages"], ["ja", "ko"])
        self.assertAlmostEqual(result["japanese"]["recognition"]["value"], 0.75)
        self.assertAlmostEqual(result["japanese"]["recognition"]["meanEvidenceStrength"], 0.6)
        self.assertAlmostEqual(result["japanese"]["recognition"]["meanUncertainty"], 0.3)
        combined = self.html + "\n" + self.app
        self.assertIn("multilingual card", combined.lower())
        self.assertIn("not isolated language", combined.lower())
        self.assertNotIn("pivot language", self.portfolio.lower())

    def test_latest_retention_strength_uncertainty_and_zero_credit_truth_survive(self):
        result = self._run_model_harness()
        retention = result["model"]["concepts"][0]["dimensions"]["retention"]
        self.assertTrue(retention["observed"])
        self.assertEqual(retention["latest"]["value"], 0.55)
        self.assertEqual(retention["latest"]["evidenceStrength"], 0.7)
        self.assertEqual(retention["latest"]["uncertainty"], 0.35)
        self.assertEqual(retention["latest"]["sourceStage"], "delayed_recall")
        self.assertFalse(retention["latest"]["masteryClaimed"])
        self.assertIn("zero credit", result["confidenceTruth"].lower())
        self.assertTrue(result["model"]["credit"]["reversible"])
        self.assertFalse(result["model"]["credit"]["independentVerification"])
        self.assertFalse(result["model"]["credit"]["pedagogicalProof"])
        combined = self.html + "\n" + self.app
        for phrase in ("Evidence strength", "Uncertainty", "Last retention", "Self-report", "reversible", "not vanity XP"):
            self.assertIn(phrase.lower(), combined.lower())

    def test_review_explanations_use_only_returned_schedule_and_quality(self):
        result = self._run_model_harness()
        self.assertEqual(result["due"]["timing"], "Due now")
        self.assertEqual(result["due"]["state"], "due")
        self.assertIn("saved delayed-recall time", result["due"]["reason"])
        self.assertIn("observation gaps", result["due"]["reason"])
        self.assertIn("does not claim mastery", result["due"]["reason"])
        self.assertEqual(result["invalid"]["state"], "unavailable")
        self.assertIn("No due date is inferred", result["invalid"]["reason"])
        self.assertIsNone(result["model"]["reviews"][1]["dueAt"])

    def test_model_allowlist_excludes_raw_private_fields_and_identifiers(self):
        result = self._run_model_harness()
        rendered = json.dumps(result, sort_keys=True)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("private_evidence", rendered)
        self.assertNotIn("raw_attempt", rendered)
        self.assertNotIn("evidence_id", rendered)
        self.assertNotIn("lesson_id", rendered)
        self.assertNotIn("learner_id", rendered)

    def test_selection_keyboard_responsive_and_forced_color_paths_are_explicit(self):
        for token in (
            '["ArrowDown", "ArrowUp", "Home", "End"]',
            'setAttribute("aria-pressed"',
            'window.matchMedia("(max-width: 1100px)")',
            'scrollIntoView({ behavior: reduced ? "auto" : "smooth"',
            'focus({ preventScroll: true })',
        ):
            self.assertIn(token, self.app)
        for token in (
            ".portfolio-console",
            ".portfolio-dossier",
            "@media (max-width: 1120px)",
            "@media (max-width: 860px)",
            "@media (max-width: 620px)",
            "prefers-reduced-motion: reduce",
            "forced-colors: active",
            '.portfolio-concept-card[aria-pressed="true"]',
            "min-height: 42px",
        ):
            self.assertIn(token, self.css)


if __name__ == "__main__":
    unittest.main()
