import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
JS_PATH = ROOT / "web" / "app.js"


class MarkupAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.inline_handlers = []
        self.inline_styles = []
        self.scripts = []
        self.links = []
        self.csp = ""

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.tags.append((tag, values))
        self.inline_handlers.extend(name for name, _value in attrs if name.startswith("on"))
        if "style" in values:
            self.inline_styles.append(values["style"])
        if tag == "script":
            self.scripts.append(values.get("src"))
        if tag == "link" and values.get("rel") == "stylesheet":
            self.links.append(values.get("href"))
        if tag == "meta" and values.get("http-equiv") == "Content-Security-Policy":
            self.csp = values.get("content", "")


class StaticUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.audit = MarkupAudit()
        cls.audit.feed(cls.html)

    def test_product_spaces_and_truth_states_are_named(self):
        labels = (
            "Today / Current Mission", "Language &amp; Quest Map", "Card Library",
            "resident evidence inspector", "Hand &amp; Deck Builder", "Practice Room",
            "Conversation &amp; Voice controls", "Character Sheet / Review Queue",
            "Contribution Studio", "Evidence Review Studio", "Sources", "Sync &amp; Recovery",
            "Privacy", "Docs", "Settings", "Loading", "Empty", "Offline", "Partial",
            "Conflict", "Unauthorized", "Retry",
        )
        for label in labels:
            self.assertIn(label.lower(), self.html.lower())
        self.assertIn('id="data-foundation-reservation-state"', self.html)
        self.assertIn('id="data-foundation-reservation-copy"', self.html)
        self.assertIn(
            "/v1/data-foundation/capacity-reservations", self.js
        )
        self.assertIn("process identities, and idempotency keys redacted", self.js)
        self.assertIn("redaction proof unavailable", self.js)
        self.assertIn("reservationRedactionsVerified", self.js)
        for flag in (
            "paths_redacted",
            "process_identities_redacted",
            "idempotency_keys_redacted",
        ):
            self.assertIn(flag, self.js)

    def test_landmarks_skip_link_labels_and_live_regions_exist(self):
        for tag in ("header", "nav", "main", "aside"):
            self.assertTrue(any(name == tag for name, _attrs in self.audit.tags), tag)
        self.assertIn('href="#onboarding-main"', self.html)
        self.assertIn('byId("skip-link").href = "#main-content"', self.js)
        self.assertIn('tabindex="-1"', self.html)
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('aria-live="assertive"', self.html)
        self.assertIn('aria-current="page"', self.html)
        self.assertNotIn("<button></button>", self.html)

    def test_csp_compatible_markup_uses_only_local_assets(self):
        self.assertFalse(self.audit.inline_handlers)
        self.assertFalse(self.audit.inline_styles)
        self.assertEqual(self.audit.scripts, ["app.js"])
        self.assertEqual(self.audit.links, ["styles.css"])
        self.assertNotIn("unsafe-inline", self.audit.csp)
        self.assertNotIn("unsafe-eval", self.audit.csp)
        for directive in ("default-src 'self'", "script-src 'self'", "style-src 'self'", "object-src 'none'", "base-uri 'none'"):
            self.assertIn(directive, self.audit.csp)
        self.assertNotIn("frame-ancestors", self.audit.csp)
        self.assertNotRegex(self.html, r'(?:src|href)=["\']https?://')

    def test_client_uses_same_origin_session_without_browser_token_storage(self):
        for route in ("/session/bootstrap", "/v1/cards", "/v1/status"):
            self.assertIn(route, self.js)
        self.assertIn('"X-Hapa-Bootstrap": "first-party-ui-v1"', self.js)
        self.assertIn('credentials: "same-origin"', self.js)
        self.assertIn('error.stage === "auth"', self.js)
        self.assertIn('id="session-connect"', self.html)
        self.assertIn('id="session-connect-retry"', self.html)
        self.assertIn('id="session-connect-state"', self.html)
        self.assertIn("There is no code to find, copy, paste, or store.", self.html)
        self.assertNotIn("/session/exchange", self.html + self.js)
        self.assertNotIn('id="session-claim-form"', self.html)
        self.assertNotIn('id="session-claim-value"', self.html)
        self.assertNotIn('name="bootstrap"', self.html)
        self.assertIn("textContent", self.js)
        self.assertNotIn("innerHTML", self.js)
        self.assertNotIn("insertAdjacentHTML", self.js)
        self.assertNotIn("localStorage", self.js)
        self.assertNotIn("sessionStorage", self.js)
        self.assertNotIn("document.cookie", self.js)
        self.assertIn("history.replaceState", self.js)

    def test_accessibility_media_queries_and_visible_focus_are_present(self):
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)
        self.assertIn(":focus-visible", self.css)
        self.assertIn("min-height: 42px", self.css)
        self.assertIn("@media (max-width: 860px)", self.css)

    def test_no_draft_or_placeholder_copy_ships(self):
        combined = self.html + "\n" + self.js
        for banned in ("lorem ipsum", "todo", "fixme", "coming soon", "work in progress"):
            self.assertIsNone(re.search(r"\b" + re.escape(banned) + r"\b", combined, re.IGNORECASE), banned)


if __name__ == "__main__":
    unittest.main()
