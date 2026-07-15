import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class IdAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, _tag, attrs):
        values = dict(attrs)
        if values.get("id"):
            self.ids.append(values["id"])


class LibraryGraphUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")

    def test_library_filters_cover_returned_dimensions(self):
        for control in (
            "card-search",
            "type-filter",
            "language-filter",
            "field-filter",
            "truth-filter",
            "evidence-filter",
            "clear-filters",
        ):
            self.assertIn('id="%s"' % control, self.html)
        for label in (
            "Card type",
            "Language",
            "Meaning field",
            "Truth / review",
            "Evidence",
            "Disputed / competing",
            "Source anchors present",
            "No source anchor returned",
        ):
            self.assertIn(label, self.html)
        self.assertIn("object.kind === fieldFilter", self.js)
        self.assertIn("truth[truthFilter] === true", self.js)
        self.assertIn("evidence[evidenceFilter] === true", self.js)

    def test_desktop_filter_grid_wraps_inside_resident_master_panel(self):
        self.assertRegex(
            self.css,
            r"\.library-filters\s*\{[^}]*grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(min\(120px,\s*100%\),\s*1fr\)\)",
        )
        self.assertNotRegex(
            self.css,
            r"\.library-filters\s*\{[^}]*grid-template-columns:\s*repeat\(5,",
        )
        self.assertRegex(self.css, r"\.select-field\s*\{[^}]*min-width:\s*0")
        self.assertRegex(self.css, r"\.clear-filters\s*\{[^}]*width:\s*100%")
        self.assertRegex(
            self.css,
            r"\.library-console\s*\{[^}]*minmax\(370px,\s*430px\)",
        )

    def test_protected_graph_and_source_endpoints_are_used_directly(self):
        self.assertIn('sources: "/v1/sources"', self.js)
        self.assertIn('graph: "/v1/graph/"', self.js)
        self.assertIn("requestJson(ROUTES.sources)", self.js)
        self.assertIn("requestJson(ROUTES.graph + encodeURIComponent(cardCode(card)))", self.js)
        self.assertIn("Promise.allSettled(cards.map", self.js)
        self.assertIn("credentials: \"same-origin\"", self.js)

    def test_relation_vocabulary_is_explicit_without_invented_authority(self):
        for label in ("Overlap", "Broader", "Narrower", "Construal", "Contrast", "Disagreement"):
            self.assertRegex(self.js, r'label: "%s"' % label)
        for statement in (
            "Reading key, not a single authority",
            "Not asserted in this Card response.",
            "this is not evidence of consensus",
            "does not invent equivalence, hierarchy, consensus, or a canonical meaning",
        ):
            self.assertIn(statement, self.js)
        self.assertIn('row.dataset.asserted = relation.asserted ? "true" : "false"', self.js)

    def test_resident_inspector_keeps_truth_evidence_and_dissent_visible(self):
        self.assertIn('id="evidence-inspector"', self.html)
        self.assertIn('id="inspector-facts"', self.html)
        self.assertIn("Truth: no selection", self.html)
        self.assertIn("Evidence: —", self.html)
        self.assertIn("Dissent: —", self.html)
        self.assertIn("none asserted ≠ consensus", self.js)
        self.assertRegex(self.css, r"\.library-console\s*\{[^}]*height:\s*calc\(100vh")
        self.assertRegex(self.css, r"\.evidence-inspector\s*\{[^}]*overflow:\s*auto")
        self.assertRegex(self.css, r"\.inspector-resident\s*\{[^}]*position:\s*sticky")
        self.assertIn('inspector.scrollIntoView({ block: "start"', self.js)

    def test_tablist_and_card_grid_have_keyboard_paths(self):
        self.assertIn('role="tablist"', self.html)
        for tab in ("overview", "relations", "evidence"):
            self.assertIn('data-inspector-tab="%s"' % tab, self.html)
        for key in ("ArrowLeft", "ArrowRight", "Home", "End"):
            self.assertIn('"%s"' % key, self.js)
        self.assertIn("setInspectorTab(tabs[index].dataset.inspectorTab, true)", self.js)
        self.assertIn("@media (max-width: 860px)", self.css)
        self.assertIn("@media (max-width: 620px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)

    def test_sources_and_claims_remain_inspectable_as_text(self):
        for node_id in ("source-registry-state", "source-registry-list", "library-index-status"):
            self.assertIn('id="%s"' % node_id, self.html)
        for field in ("Authority", "Modification", "Scope", "Supports", "License", "Permitted use", "Risk / limitation", "Confidence & uncertainty", "Validation facets", "Dissent links"):
            self.assertIn(field, self.js)
        for forbidden in ("innerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage", "indexedDB"):
            self.assertNotIn(forbidden, self.js)
        self.assertIn('term.includes("URL") ? "source-url"', self.js)

    def test_markup_ids_remain_unique(self):
        audit = IdAudit()
        audit.feed(self.html)
        duplicates = sorted({value for value in audit.ids if audit.ids.count(value) > 1})
        self.assertEqual(duplicates, [])


if __name__ == "__main__":
    unittest.main()
