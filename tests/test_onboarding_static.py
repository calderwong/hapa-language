import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class OnboardingStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

    def test_five_step_keyboard_flow_has_back_next_review_and_finish(self):
        for number in range(5):
            self.assertIn('data-onboarding-step="%d"' % number, self.html)
            self.assertIn('data-step-marker="%d"' % number, self.html)
        for control in ("onboarding-back", "onboarding-next", "onboarding-finish"):
            self.assertIn('id="%s"' % control, self.html)
        self.assertIn("Review your local profile", self.html)
        self.assertIn("setOnboardingStep", self.js)
        self.assertIn('event.key === "Escape"', self.js)
        self.assertIn("legend.focus()", self.js)

    def test_language_and_goal_choices_are_plural_without_a_pivot(self):
        self.assertGreaterEqual(len(re.findall(r'name="known_language"', self.html)), 7)
        self.assertGreaterEqual(len(re.findall(r'name="goal"', self.html)), 5)
        self.assertIn("Choose as many as apply", self.html)
        self.assertIn("does not establish a primary language", self.html)
        self.assertIn("universal pivot", self.html)
        self.assertNotIn('name="primary_language"', self.html)
        self.assertNotIn('name="pivot_language"', self.html)

    def test_defaults_are_private_and_standing_grants_cannot_be_selected(self):
        self.assertIn("Private learning is the fixed default", self.html)
        self.assertIn("No raw-attempt export", self.html)
        self.assertNotRegex(self.html, r'id="privacy-acknowledged"[^>]*checked')
        self.assertRegex(self.html, r'name="voice_grant" disabled')
        self.assertRegex(self.html, r'name="sync_grant" disabled')
        self.assertIn("standing voice and sync grants remain unavailable", self.html)
        self.assertIn("Per-attempt only", self.html)
        self.assertIn("No standing grant is available here", self.html)
        self.assertIn("Voice: not granted · Peer sync: not granted", self.html)

    def test_profile_and_consent_use_real_protected_idempotent_routes(self):
        for route in ("/v1/profile", "/v1/profile/onboarding", "/v1/profile/consent"):
            self.assertIn(route, self.js)
        self.assertIn('"Idempotency-Key"', self.js)
        self.assertIn("onboarding_complete !== true", self.js)
        self.assertIn("showApplication(state.profile)", self.js)
        self.assertIn('purpose: button.dataset.consentPurpose, allowed: false', self.js)
        for forbidden in ("localStorage", "sessionStorage", "indexedDB", "document.cookie"):
            self.assertNotIn(forbidden, self.js)

    def test_onboarding_has_truthful_operational_and_small_screen_states(self):
        for label in ("Loading profile", "Empty profile", "Unauthorized", "Offline", "Retry profile", "Profile unavailable", "No custom languages added"):
            self.assertIn(label, self.html + self.js)
        self.assertIn("@media (max-width: 620px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('role="alert" tabindex="-1"', self.html)


if __name__ == "__main__":
    unittest.main()
