import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
JAVASCRIPT = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
STYLES = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")


def function_block(name, next_name):
    start = JAVASCRIPT.index("function " + name + "(")
    end = JAVASCRIPT.index("function " + next_name + "(", start)
    return JAVASCRIPT[start:end]


class RecommendationUiTests(unittest.TestCase):
    def test_today_has_resident_preview_truth_and_polite_live_region(self):
        for identifier in (
            "why-next",
            "recommendation-obligations",
            "recommendation-factor-list",
            "recommendation-bridge-list",
            "recommendation-policy-digest",
            "recommendation-projection-digest",
        ):
            self.assertIn('id="%s"' % identifier, HTML)
        disclosure = re.search(
            r'<p class="recommendation-disclosure"[^>]+>', HTML
        ).group(0)
        self.assertIn('role="status"', disclosure)
        self.assertIn('aria-live="polite"', disclosure)
        self.assertIn('aria-atomic="true"', disclosure)
        self.assertIn('<time id="recommendation-as-of">', HTML)
        self.assertIn('time.setAttribute("datetime", projection.asOf)', JAVASCRIPT)

    def test_all_twelve_factors_are_named_and_range_values_are_exposed(self):
        constants = JAVASCRIPT[
            JAVASCRIPT.index("const RECOMMENDATION_FACTORS"):
            JAVASCRIPT.index("const RECOMMENDATION_FACTOR_KEYS")
        ]
        keys = re.findall(r'key: "([a-z_]+)"', constants)
        self.assertEqual(
            keys,
            [
                "functional_communicative_leverage",
                "compositional_leverage",
                "conceptual_divergence",
                "transfer_risk",
                "social_misunderstanding_risk",
                "cultural_perspective_gain",
                "emotional_leverage",
                "personal_relevance",
                "evidence_confidence",
                "retention_gain",
                "bridge_strength",
                "interaction_cost",
            ],
        )
        factor_renderer = function_block(
            "renderRecommendationFactors", "renderRecommendationBridges"
        )
        for attribute in (
            'input.type = "range"',
            'input.min = "0"',
            'input.max = "2"',
            'input.step = "0.1"',
            '"aria-valuenow"',
            '"aria-valuetext"',
        ):
            self.assertIn(attribute, factor_renderer)
        self.assertNotIn(".focus(", factor_renderer)
        projection_renderer = function_block(
            "renderRecommendationProjection", "showRecommendationFailure"
        )
        self.assertIn("document.activeElement.dataset.recommendationWeight", projection_renderer)
        self.assertIn("restored.focus({ preventScroll: true })", projection_renderer)

    def test_browser_preserves_server_order_and_has_no_first_card_fallback(self):
        normalizer = function_block(
            "normalizeRecommendationProjection", "recommendationCard"
        )
        deck = function_block(
            "renderRecommendationDeck", "renderRecommendationObligations"
        )
        self.assertNotIn(".sort(", normalizer)
        self.assertNotIn(".sort(", deck)
        self.assertIn("recommendations.map", normalizer)
        self.assertIn("rows.forEach", deck)
        self.assertNotIn("state.cards[0]", JAVASCRIPT)
        selected = function_block("selectedLessonCard", "resolvedLessonBundle")
        self.assertIn("currentRecommendation()", selected)
        self.assertNotIn("selectedBundle", selected)
        select_card = function_block("selectCard", "recommendationText")
        self.assertNotIn("populateMission", select_card)

    def test_slider_preview_posts_exact_contract_without_idempotency_or_storage(self):
        preview = function_block("refreshRecommendations", "handleMissionAction")
        request = function_block("recommendationRequest", "refreshRecommendations")
        self.assertIn('method: "POST"', preview)
        self.assertIn('"X-Hapa-CSRF": state.csrf', preview)
        self.assertNotIn("Idempotency-Key", preview)
        for field in (
            "schema_version",
            "learner_id",
            "as_of",
            "limit",
            "weights",
            "dry_run",
        ):
            self.assertIn(field, request)
        self.assertIn("scheduleRecommendationPreview()", JAVASCRIPT)
        self.assertNotIn("localStorage", JAVASCRIPT)
        self.assertNotIn("sessionStorage", JAVASCRIPT)

    def test_browser_projection_drops_private_bridge_identifiers(self):
        bridge = function_block(
            "normalizeRecommendationBridge", "normalizeRecommendationRow"
        )
        for private_field in (
            "hypothesis_id",
            "evidence_ids",
            "counterevidence_ids",
        ):
            self.assertNotIn(private_field, bridge)
        self.assertIn("evidenceCount", bridge)
        self.assertIn("counterevidenceCount", bridge)

    def test_review_due_is_a_navigation_action_not_a_lesson_mutation(self):
        action = function_block("handleMissionAction", "navigateToView")
        review_branch = action[action.index('row.action === "review_due"'):]
        self.assertIn('navigateToView("character", true)', review_branch)
        self.assertIn("return;", review_branch)
        self.assertLess(review_branch.index("return;"), review_branch.index("beginLesson();"))

    def test_deck_titles_and_factor_truth_do_not_clip(self):
        deck_card = re.search(r"\.deck-card \{([^}]*)\}", STYLES).group(1)
        deck_title = re.search(r"\.deck-card strong \{([^}]*)\}", STYLES).group(1)
        factor_readout = re.search(r"\.factor-readout \{([^}]*)\}", STYLES).group(1)
        self.assertIn("min-width: 0", deck_card)
        self.assertIn("max-width: 100%", deck_card)
        self.assertIn("-webkit-line-clamp: 2", deck_title)
        self.assertIn("overflow-wrap: anywhere", deck_title)
        self.assertIn("white-space: normal", factor_readout)
        self.assertIn("overflow-wrap: anywhere", factor_readout)
        self.assertNotIn("text-overflow: ellipsis", factor_readout)

    def test_recommendation_panel_has_mobile_reduced_motion_and_forced_color_rules(self):
        self.assertIn("@media (max-width: 620px)", STYLES)
        mobile = STYLES[STYLES.index("@media (max-width: 620px)"):]
        self.assertIn(".factor-list, .recommendation-metadata", mobile)
        reduced = STYLES[STYLES.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn(".deck-card", reduced)
        self.assertIn(".factor-control input", reduced)
        forced = STYLES[STYLES.index("@media (forced-colors: active)"):]
        for selector in (
            ".recommendation-factors",
            ".recommendation-bridges",
            ".factor-control",
            ".bridge-record",
            ".obligation-strip > div",
            ".deck-card",
        ):
            self.assertIn(selector, forced)


if __name__ == "__main__":
    unittest.main()
