import json
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
APP = (ROOT / "web" / "app.js").read_text(encoding="utf-8")


class DocumentationUiTests(unittest.TestCase):
    def test_reader_has_searchable_card_master_detail_and_explicit_states(self):
        for token in (
            'id="docs-search"', 'id="docs-category"', 'id="docs-refresh"',
            'id="docs-list" role="listbox"', 'aria-orientation="vertical"',
            'id="docs-reader" tabindex="-1"', 'id="docs-content"',
            'id="docs-source"', 'id="docs-review"', 'id="docs-evidence"', 'id="docs-digest"',
        ):
            self.assertIn(token, HTML)
        for copy in ("Loading documentation", "No matching documents", "Documentation unavailable", "Retry manifest", "Document unavailable"):
            self.assertIn(copy, HTML + APP)
        self.assertIn('button.dataset.state = selected ? "selected" : "idle"', APP)
        self.assertIn('button.setAttribute("aria-controls", "docs-reader")', APP)
        self.assertIn("function syncDocumentationSelection()", APP)
        selection_body = APP.split("async function selectDocumentation", 1)[1].split("async function loadDocumentation", 1)[0]
        self.assertIn("syncDocumentationSelection();", selection_body)
        self.assertNotIn("renderDocumentationList();", selection_body)

    def test_reader_is_text_only_digest_checked_and_keyboard_accessible(self):
        self.assertNotIn("innerHTML", APP)
        self.assertNotIn("insertAdjacentHTML", APP)
        self.assertIn('byId("docs-content").textContent = content', APP)
        self.assertIn('crypto.subtle.digest("SHA-256"', APP)
        self.assertIn('digest !== entry.digest', APP)
        for key in ("ArrowDown", "ArrowUp", "Home", "End", "Enter"):
            self.assertIn(key, APP)
        self.assertIn('event.key !== "/"', APP)
        self.assertIn('window.matchMedia("(max-width: 1120px)")', APP)
        self.assertIn('window.matchMedia("(prefers-reduced-motion: reduce)")', APP)
        self.assertIn('.docs-record[aria-selected="true"]', CSS)
        self.assertIn("@media (forced-colors: active)", CSS)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the browser model harness")
    def test_browser_manifest_model_drops_hostile_paths_and_fields(self):
        script = r'''
const fs = require("fs");
const source = fs.readFileSync(process.argv[1], "utf8");
const anchor = source.indexOf("global.HapaSession");
const start = source.indexOf(";(function (global)", anchor);
const end = source.indexOf("\n\n(function ()", start);
eval(source.slice(start, end));
const base = {
  id: "docs.user", title: "User guide", kind: "document", category: "user",
  status: "current", source_path: "docs/USER_GUIDE.md", request_path: "/docs/USER_GUIDE.md",
  sha256: "a".repeat(64), reviewed_on: "2026-07-15", evidence_class: "normative_contract",
  summary: "Safe summary", secret: "must-not-survive"
};
const bad = Object.assign({}, base, {id: "bad", request_path: "/docs/../secret.md"});
const rows = HapaDocs.normalize({schema_version: "hapa.language.documentation-manifest.v1", entries: [bad, base]});
console.log(JSON.stringify({rows, filtered: HapaDocs.filter(rows, "user", "all").length}));
'''
        result = subprocess.run(["node", "-e", script, str(ROOT / "web" / "app.js")], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(len(value["rows"]), 1)
        self.assertEqual(value["filtered"], 1)
        self.assertNotIn("secret", value["rows"][0])


if __name__ == "__main__":
    unittest.main()
