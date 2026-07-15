import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
APP_PATH = ROOT / "web" / "app.js"
PRODUCTION_PATH = ROOT / "data" / "multimodal" / "c08.json"
SYNTHETIC_PATH = ROOT / "tests" / "fixtures" / "c08-synthetic-multimodal-timeline.json"
CANARY = "HAPA_PRIVATE_CANARY_MULTIMODAL_RAW_MEDIA"


class GestureTimelineUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.app = APP_PATH.read_text(encoding="utf-8")
        cls.production_record = json.loads(PRODUCTION_PATH.read_text(encoding="utf-8"))
        cls.synthetic_record = json.loads(SYNTHETIC_PATH.read_text(encoding="utf-8"))

    def _run_model_harness(self):
        harness = r'''
global.window = global;
global.navigator = {language: "en"};
const source = require("fs").readFileSync("web/app.js", "utf8");
eval(source.slice(0, source.indexOf("\n(function () {")));
const canary = %s;
const production = HapaMultimodal.production({
  candidate_code: "C08",
  availability: {
    gaps: {licensed_audio_video: "Licensed natural audio/video is missing."},
    private_raw_media: canary
  },
  raw_media: canary,
  transcript: canary
});
const synthetic = HapaMultimodal.synthetic();
process.stdout.write(JSON.stringify({
  production,
  synthetic,
  orderedSegments: HapaMultimodal.allSegments(synthetic),
  firstCaption: HapaMultimodal.captionAt(synthetic, 250),
  gapCaption: HapaMultimodal.captionAt(synthetic, 1500),
  formatted: HapaMultimodal.formatTime(1650),
  tiers: HapaMultimodal.TIERS
}));
''' % json.dumps(CANARY)
        result = subprocess.run(
            ["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_production_surface_fails_closed_without_media_or_timing(self):
        result = self._run_model_harness()
        production = result["production"]
        self.assertEqual(production["candidateCode"], "C08")
        self.assertEqual(production["truthState"], "candidate_media_unavailable")
        self.assertFalse(production["playable"])
        self.assertIsNone(production["duration"])
        self.assertEqual(production["captions"], [])
        self.assertFalse(any(tier["segments"] for tier in production["tiers"]))
        self.assertNotIn(CANARY, json.dumps(production, sort_keys=True))
        self.assertNotRegex(self.html, r"<video\b")
        self.assertNotRegex(self.app, r'element\("video"')
        for phrase in (
            "licensed video unavailable",
            "no video element",
            "No playable source",
            "No timing inferred",
        ):
            self.assertIn(phrase.lower(), (self.html + self.app + self.css).lower())

    def test_synthetic_fixture_matches_protocol_geometry_and_stays_non_evidence(self):
        result = self._run_model_harness()
        synthetic = result["synthetic"]
        fixture_tiers = {
            tier["kind"]: [(segment["segment_id"], segment["start_ms"], segment["end_ms"])
                           for segment in tier["segments"]]
            for tier in self.synthetic_record["annotations"]["tiers"]
        }
        model_tiers = {
            tier["key"]: [(segment["id"], segment["start"], segment["end"])
                          for segment in tier["segments"]]
            for tier in synthetic["tiers"]
        }
        self.assertEqual(model_tiers, fixture_tiers)
        self.assertEqual(synthetic["truthState"], "synthetic_protocol_non_evidence")
        self.assertFalse(synthetic["playable"])
        self.assertEqual(synthetic["duration"], 4000)
        self.assertEqual(model_tiers["function"], [])
        self.assertEqual(model_tiers["interpretation"], [])
        self.assertEqual(len(result["orderedSegments"]), 12)
        self.assertEqual(result["firstCaption"]["id"], "syn-caption-a")
        self.assertIsNone(result["gapCaption"])
        self.assertEqual(result["formatted"], "00:01.65")
        self.assertTrue(all("non-evidence" in segment["provenance"].lower()
                            for segment in result["orderedSegments"]))

    def test_exact_annotation_lanes_and_signed_language_boundary_are_visible(self):
        result = self._run_model_harness()
        expected = [
            "speech", "prosody", "hands", "head", "gaze", "face", "posture",
            "phase", "function", "interpretation",
        ]
        self.assertEqual([tier["key"] for tier in result["tiers"]], expected)
        signed = [language for language in result["synthetic"]["languages"]
                  if language["modality"] == "signed"]
        self.assertEqual(signed[0]["code"], "ase")
        self.assertNotIn("signed_language", expected)
        for phrase in (
            "Signed languages are languages, never gesture tiers",
            "Hypothesized function",
            "Cultural interpretation",
            "Empty on purpose · no synthetic assertion",
        ):
            self.assertIn(phrase, self.app)

    def test_media_annotations_pose_and_claims_have_independent_version_ledger(self):
        result = self._run_model_harness()
        expected_production = [
            self.production_record[key]["identity"]
            for key in ("raw_media", "annotations", "derived_pose", "claims")
        ]
        expected_synthetic = [
            self.synthetic_record[key]["identity"]
            for key in ("raw_media", "annotations", "derived_pose", "claims")
        ]
        for model, expected in (
            (result["production"], expected_production),
            (result["synthetic"], expected_synthetic),
        ):
            self.assertEqual([record["id"] for record in model["records"]],
                             [identity["global_id"] for identity in expected])
            self.assertEqual([record["version"] for record in model["records"]],
                             [identity["version"] for identity in expected])
            self.assertEqual(len({record["id"] for record in model["records"]}), 4)
        self.assertIn("Independent version ledger", self.app)
        self.assertIn("Media, annotations, pose, and claims do not collapse", self.app)

    def test_timeline_has_text_caption_and_keyboard_equivalents(self):
        self.assertIn('data-inspector-tab="multimodal"', self.html)
        self.assertIn('role="tabpanel"', self.html)
        for token in (
            '["ArrowLeft", "ArrowRight", "Home", "End"]',
            '["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"]',
            'setAttribute("aria-pressed"',
            'button.tabIndex = model.mode === option.key ? 0 : -1',
            'setAttribute("aria-live", "polite")',
            'setAttribute("role", "status")',
            'button.focus()',
            'event.preventDefault()',
            "Captions / textual equivalent",
            "Time stays attached to provenance",
        ):
            self.assertIn(token, self.app)

    def test_responsive_reduced_motion_and_degraded_modes_are_explicit(self):
        for token in (
            ".multimodal-dossier",
            ".multimodal-stage-visual",
            ".multimodal-lane-track",
            ".multimodal-version-list",
            "@media (max-width: 1120px)",
            "@media (max-width: 860px)",
            "@media (max-width: 620px)",
            "prefers-reduced-motion: reduce",
            "forced-colors: active",
            ".multimodal-segment[aria-pressed=\"true\"]",
            "min-height: 42px",
        ):
            self.assertIn(token, self.css)
        for token in (
            "Video unavailable",
            "License absent",
            "Captions unavailable",
            "Derived pose",
            "Synthetic empty video canvas; no media bytes",
        ):
            self.assertIn(token, self.app)


if __name__ == "__main__":
    unittest.main()
