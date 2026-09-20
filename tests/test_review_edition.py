import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.cli import main
from hapa_language.review_edition import FILES, load_review_edition, priority_interval, validate_pilot
from hapa_language.service import HapaLanguageService, ServiceError

ROOT = Path(__file__).resolve().parents[1]


class ReviewEditionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = HapaLanguageService(state_root=self.temp.name)

    def pilot(self):
        return json.loads((ROOT / "data/review-edition" / FILES[0]).read_text())

    def test_two_drafts_stable_digest_defensive_and_not_in_catalog(self):
        result = self.service.review_edition()
        self.assertEqual(result["count"], 2)
        self.assertEqual(self.service.cards()["count"], 10)
        self.assertEqual(result["coverage"]["independently_reviewed_cards"], 0)
        for card in result["cards"]:
            self.assertEqual(len(card["revision_sha256"]), 64)
            self.assertFalse(card["accepted_for_teaching"])
            self.assertIsNone(card["hypercore_key"])
        original = copy.deepcopy(result)
        result["cards"][0]["title"] = "tamper"
        self.assertEqual(self.service.review_edition(), original)

    def test_cli_service_parity_and_no_ledger_writes(self):
        before = self.service.storage.events("private"), self.service.storage.events("public")
        out, err = io.StringIO(), io.StringIO()
        status = main(["--state-root", self.temp.name, "review-edition"], stdout=out, stderr=err)
        self.assertEqual(status, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue()), self.service.review_edition())
        self.assertEqual(before, (self.service.storage.events("private"), self.service.storage.events("public")))

    def test_authority_and_dangling_source_fail_closed(self):
        for key, value in (("accepted_for_teaching", True), ("hypercore_key", "a" * 64), ("publication_status", "acknowledged"), ("status", "reviewed"), ("revision", True)):
            card = self.pilot(); card[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError): validate_pilot(card)
        card = self.pilot(); card["claims"][0]["source_ids"] = ["invented-source"]
        with self.assertRaises(ValueError): validate_pilot(card)
        card = self.pilot(); card["claims"][0]["status"] = "accepted_for_teaching"
        with self.assertRaises(ValueError): validate_pilot(card)

    def test_unsafe_urls_duplicate_sources_unknown_fields_and_scores_rejected(self):
        for url in ("javascript:alert(1)", "http://example.org", "https://secret@example.org"):
            card = self.pilot(); card["sources"][0]["url"] = url
            with self.subTest(url=url), self.assertRaises(ValueError): validate_pilot(card)
        card = self.pilot(); card["sources"].append(copy.deepcopy(card["sources"][0]))
        with self.assertRaises(ValueError): validate_pilot(card)
        card = self.pilot(); card["accepted"] = True
        with self.assertRaises(ValueError): validate_pilot(card)
        for score in (True, float("nan"), 5, -1, "3"):
            card = self.pilot(); card["rank"]["factors"]["application"] = score
            with self.subTest(score=score), self.assertRaises(ValueError): validate_pilot(card)

    def test_unknown_not_renormalized_and_cost_inverted(self):
        factors = self.pilot()["rank"]["factors"]
        known = priority_interval(factors)
        self.assertEqual(known["minimum"], known["maximum"])
        factors["information_loss"] = None
        unknown = priority_interval(factors)
        self.assertEqual(unknown["maximum"] - unknown["minimum"], 15)
        factors["cost"] = 4
        self.assertLess(priority_interval(factors)["minimum"], unknown["minimum"])

    def test_missing_and_symlinked_pilot_do_not_fallback_to_catalog(self):
        root = Path(self.temp.name) / "data"; root.mkdir()
        with self.assertRaises(ValueError): load_review_edition(root)
        (root / "review-edition").symlink_to(ROOT / "data/review-edition")
        with self.assertRaises(ValueError): load_review_edition(root)
        with mock.patch("hapa_language.review_edition.load_review_edition", side_effect=ValueError("private path")):
            with self.assertRaises(ServiceError) as caught: self.service.review_edition()
        self.assertEqual(caught.exception.code, "review_edition_unavailable")
        self.assertNotIn("private path", str(caught.exception))

    def test_ui_uses_safe_text_and_private_explicit_feedback_export(self):
        source = (ROOT / "web/review-edition.js").read_text()
        for unsafe in ("innerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage"):
            self.assertNotIn(unsafe, source)
        for required in ("revision_sha256", "unverified_editorial_feedback_not_teaching_approval", "scrollIntoView", "sourceLink", "same-origin"):
            self.assertIn(required, source)


if __name__ == "__main__":
    unittest.main()
