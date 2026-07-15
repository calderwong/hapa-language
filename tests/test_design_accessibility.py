import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")


def function_source(name, next_name):
    match = re.search(
        rf"^  (?:async )?function {re.escape(name)}\b(?P<body>.*?)"
        rf"(?=^  (?:async )?function {re.escape(next_name)}\b)",
        APP,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        raise AssertionError(f"function boundary not found: {name} -> {next_name}")
    return match.group("body")


class NeoBladeAccessibilityContractTests(unittest.TestCase):
    def test_danger_notifications_persist_until_explicit_acknowledgement(self):
        source = function_source("toast", "newIdempotencyKey")
        self.assertIn('node.dataset.intent = success ? "success" : "danger"', source)
        self.assertIn('node.setAttribute("role", success ? "status" : "alert")', source)
        self.assertIn('dismiss.setAttribute("aria-label", "Dismiss error notification")', source)
        self.assertIn('dismiss.addEventListener("click", () => node.remove())', source)
        self.assertIn("region.append(node)", source)
        self.assertIn("if (success) window.setTimeout", source)
        self.assertNotIn("region.replaceChildren", source)
        self.assertRegex(
            HTML,
            r'<div class="toast-region" id="toast-region" role="region" aria-label="Notifications">',
        )
        for token in (".toast-dismiss", "min-width: 42px", "min-height: 42px"):
            self.assertIn(token, CSS)

    def test_composite_card_lists_expose_orientation_selection_and_detail_relationships(self):
        for element_id in (
            "contribution-list",
            "review-case-list",
            "conflict-list",
            "recovery-list",
        ):
            pattern = rf'id="{element_id}"[^>]*role="listbox"[^>]*aria-label="[^"]+"[^>]*aria-orientation="vertical"'
            self.assertRegex(HTML, pattern, element_id)
        self.assertIn('id="recovery-actions" class="recovery-actions" role="group"', HTML)
        for detail_id in (
            "contribution-receipt",
            "review-detail",
            "evidence-inspector",
            "conflict-detail",
            "portfolio-dossier",
            "recovery-detail",
        ):
            self.assertIn(f'setAttribute("aria-controls", "{detail_id}")', APP)

    def test_conflict_roving_focus_targets_the_newly_rendered_option(self):
        render = function_source("renderConflictList", "renderConflictDetail")
        self.assertIn("const selectedVisible = entries.some", render)
        self.assertIn("button.tabIndex = selected || (!selectedVisible", render)
        handler = APP.split('byId("conflict-list").addEventListener("keydown"', 1)[1].split(
            'byId("conflict-action-form")', 1
        )[0]
        self.assertIn('all(".conflict-list-item", event.currentTarget)', handler)
        self.assertIn(".find((button) => button.dataset.conflictArtifactId === artifactId)", handler)
        self.assertIn("if (selected) selected.focus()", handler)
        self.assertNotIn("buttons[index].focus()", handler)

    def test_selection_to_detail_reveal_is_top_aligned_responsive_and_motion_safe(self):
        atlas = APP.split("function selectCard", 1)[1].split("function renderQuest", 1)[0]
        self.assertIn("inspector.scrollTop = 0", atlas)
        self.assertIn('matchMedia("(max-width: 860px)")', atlas)
        self.assertIn('matchMedia("(prefers-reduced-motion: reduce)")', atlas)

        portfolio = function_source("selectPortfolioConcept", "renderLearningProgress")
        self.assertIn("dossier.scrollTop = 0", portfolio)
        self.assertIn('window.matchMedia("(max-width: 1100px)")', portfolio)
        self.assertIn('window.matchMedia("(prefers-reduced-motion: reduce)")', portfolio)
        self.assertIn('dossier.focus({ preventScroll: true })', portfolio)

        recovery = function_source("selectRecoverySnapshot", "refreshRecovery")
        self.assertIn("renderRecoveryDetail(null)", recovery)
        self.assertIn('detail.setAttribute("aria-busy", "true")', recovery)
        self.assertGreaterEqual(recovery.count('detail.setAttribute("aria-busy", "false")'), 2)
        self.assertIn('window.matchMedia("(max-width: 1120px)")', recovery)
        self.assertIn('window.matchMedia("(prefers-reduced-motion: reduce)")', recovery)
        self.assertIn("detail.scrollIntoView", recovery)
        self.assertIn("detail.focus", recovery)
        self.assertIn('button.setAttribute("aria-controls", "recovery-detail")', APP)
        self.assertIn("button.tabIndex = selected ? 0 : -1", APP)

    def test_accessibility_modes_cover_focus_selection_recovery_and_notifications(self):
        self.assertIn("@media (prefers-reduced-motion: reduce)", CSS)
        self.assertIn("@media (forced-colors: active)", CSS)
        forced = CSS.split("@media (forced-colors: active)", 1)[1]
        for token in (
            ":focus-visible",
            '.portfolio-concept-card[aria-pressed="true"]',
            '.recovery-list-item[aria-selected="true"]',
            ".toast-dismiss",
        ):
            self.assertIn(token, forced)


if __name__ == "__main__":
    unittest.main()
