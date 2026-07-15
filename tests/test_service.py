import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.service import HapaLanguageService, ServiceError


ROOT = Path(__file__).resolve().parents[1]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_public_health_is_constant_and_status_is_truthful(self):
        first = self.service.health()
        first["status"] = "tampered"
        self.assertEqual(self.service.health()["status"], "ok")
        status = self.service.status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["content"]["cards"], 10)
        self.assertEqual(status["content"]["sources"], 23)
        self.assertEqual(
            status["content"]["truth_state"],
            "candidate_not_accepted_for_teaching",
        )
        rendered = json.dumps(status)
        self.assertNotIn(self.temporary.name, rendered)

    def test_cards_bundle_graph_claims_and_sources_without_shared_mutation(self):
        listing = self.service.cards()
        self.assertEqual(listing["count"], 10)
        bundle = self.service.card("C01")
        self.assertTrue(bundle["graph"]["objects"])
        self.assertTrue(bundle["claims"]["claims"])
        self.assertTrue(bundle["sources"])
        bundle["card"]["validation_facets"].append("accepted_for_teaching")
        self.assertNotIn(
            "accepted_for_teaching", self.service.card("C01")["card"]["validation_facets"]
        )
        with self.assertRaises(ServiceError) as missing:
            self.service.card("C99")
        self.assertEqual(missing.exception.status, 404)

    def test_readiness_and_capabilities_match_the_implemented_surface(self):
        self.assertEqual(self.service.readiness()["status"], "ready")
        capabilities = self.service.capabilities()["capabilities"]
        self.assertEqual(capabilities["health"]["auth"], "public")
        self.assertEqual(capabilities["cards"]["status"], "available")
        self.assertEqual(capabilities["peer_sync"]["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()

