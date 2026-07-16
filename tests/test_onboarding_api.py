import http.client
import json
import tempfile
import threading
import unittest

from hapa_language.api import create_server


class OnboardingApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, key=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=3)
        headers = {"Host": self.host, "Authorization": "Bearer " + self.server.api_token}
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        result = response.status, payload
        connection.close()
        return result

    def browser_request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=3)
        request_headers = {"Host": self.host}
        request_headers.update(headers or {})
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        result = response.status, dict(response.getheaders()), payload
        connection.close()
        return result

    @staticmethod
    def onboarding():
        return {
            "learner_id": "learner:local",
            "known_languages": ["日本語", "Italiano", "American Sign Language"],
            "goals": ["notice_meaning_differences", "conversation"],
            "privacy_acknowledged": True,
            "voice_preference": "not_now",
            "sync_preference": "ask_if_available",
        }

    def test_profile_is_event_backed_idempotent_and_existing_profile_bypasses(self):
        empty = self.request("GET", "/v1/profile")[1]["profile"]
        self.assertFalse(empty["onboarding_complete"])
        self.assertEqual(empty["known_languages"], [])
        self.assertEqual(empty["custody"], "local_private")

        first = self.request("POST", "/v1/profile/onboarding", self.onboarding(), "onboard-1")
        replay = self.request("POST", "/v1/profile/onboarding", self.onboarding(), "onboard-1")
        self.assertEqual(first[0], 200)
        self.assertFalse(first[1]["receipt"]["idempotent"])
        self.assertTrue(replay[1]["receipt"]["idempotent"])
        profile = self.request("GET", "/v1/profile")[1]["profile"]
        self.assertTrue(profile["onboarding_complete"])
        self.assertEqual(profile["known_languages"], self.onboarding()["known_languages"])
        self.assertNotIn("primary_language", profile)
        self.assertNotIn("pivot_language", profile)
        self.assertEqual(profile["privacy_defaults"]["raw_attempt_export"], "never")
        self.assertTrue(profile["privacy_acknowledgement"]["acknowledged"])
        self.assertEqual(self.request("POST", "/v1/profile/onboarding", self.onboarding(), "onboard-2")[0], 409)
        self.assertEqual(self.server.service.storage.events("public"), [])
        self.assertEqual(self.server.service.storage.events("private")[0]["event_type"], "profile.onboarded")

    def test_unavailable_grants_fail_closed_and_revocations_are_independent(self):
        self.assertEqual(self.request("POST", "/v1/profile/onboarding", self.onboarding(), "onboard-1")[0], 200)
        for purpose in ("voice_capture", "peer_sync"):
            grant = self.request(
                "POST", "/v1/profile/consent",
                {"learner_id": "learner:local", "purpose": purpose, "allowed": True},
                "grant-" + purpose,
            )
            self.assertEqual(grant[0], 409)
            self.assertEqual(grant[1]["error"]["code"], "capability_unavailable")

        voice = self.request(
            "POST", "/v1/profile/consent",
            {"learner_id": "learner:local", "purpose": "voice_capture", "allowed": False},
            "revoke-voice",
        )
        sync = self.request(
            "POST", "/v1/profile/consent",
            {"learner_id": "learner:local", "purpose": "peer_sync", "allowed": False},
            "revoke-sync",
        )
        self.assertEqual(voice[0], 200)
        self.assertEqual(sync[0], 200)
        self.assertNotEqual(voice[1]["receipt"]["event_id"], sync[1]["receipt"]["event_id"])
        consents = self.request("GET", "/v1/profile")[1]["profile"]["consents"]
        self.assertEqual(consents["voice_capture"]["status"], "revoked")
        self.assertEqual(consents["peer_sync"]["status"], "revoked")
        self.assertFalse(consents["voice_capture"]["allowed"])
        self.assertFalse(consents["peer_sync"]["allowed"])

    def test_required_choices_and_privacy_acknowledgement_are_validated(self):
        invalid = self.onboarding()
        invalid["known_languages"] = []
        self.assertEqual(self.request("POST", "/v1/profile/onboarding", invalid, "invalid-languages")[0], 400)
        invalid = self.onboarding()
        invalid["privacy_acknowledged"] = False
        result = self.request("POST", "/v1/profile/onboarding", invalid, "invalid-privacy")
        self.assertEqual(result[0], 400)
        self.assertEqual(result[1]["error"]["code"], "privacy_acknowledgement_required")
        invalid = self.onboarding()
        invalid["goals"] = ["decorative_xp"]
        self.assertEqual(self.request("POST", "/v1/profile/onboarding", invalid, "invalid-goal")[0], 400)

    def test_browser_onboarding_requires_same_origin_session_csrf_and_idempotency(self):
        origin = "http://" + self.host
        exchanged = self.browser_request(
            "POST",
            "/session/bootstrap",
            headers={
                "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        self.assertEqual(exchanged[0], 200)
        self.assertEqual(exchanged[2]["session_state"], "created")
        cookie = exchanged[1]["Set-Cookie"].split(";", 1)[0]
        csrf = exchanged[2]["csrf_token"]
        base_headers = {"Origin": origin, "Cookie": cookie, "Idempotency-Key": "browser-onboard"}
        self.assertEqual(self.browser_request("POST", "/v1/profile/onboarding", self.onboarding(), base_headers)[0], 403)
        base_headers["X-Hapa-CSRF"] = csrf
        self.assertEqual(self.browser_request("POST", "/v1/profile/onboarding", self.onboarding(), base_headers)[0], 200)


if __name__ == "__main__":
    unittest.main()
