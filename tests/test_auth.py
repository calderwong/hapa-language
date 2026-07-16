import os
import tempfile
import unittest
from pathlib import Path

from hapa_language.auth import (
    AuthManager,
    AuthorizationError,
    LOCAL_UI_BOOTSTRAP_HEADER,
    LOCAL_UI_BOOTSTRAP_INTENT,
    SESSION_COOKIE,
    load_or_create_bearer_token,
    reject_credentials_in_target,
    require_literal_loopback,
    validate_request_origin,
)


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.clock_value = [1000.0]
        self.manager = AuthManager(
            Path(self.temporary.name),
            clock=lambda: self.clock_value[0],
            session_ttl_seconds=30,
        )
        self.host = "127.0.0.1:8893"
        self.origin = "http://127.0.0.1:8893"

    def tearDown(self):
        self.temporary.cleanup()

    def test_bearer_is_atomic_owner_only_and_constant_authority(self):
        token = load_or_create_bearer_token(self.temporary.name)
        self.assertEqual(token, load_or_create_bearer_token(self.temporary.name))
        path = Path(self.temporary.name) / "secrets" / "api-token"
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        context = self.manager.authorize_bearer(
            "Bearer " + token, host_header=self.host
        )
        self.assertEqual(context.authority, "bearer")
        with self.assertRaises(AuthorizationError):
            self.manager.authorize_bearer("Bearer wrong", host_header=self.host)

    def test_automatic_local_ui_session_is_signed_resumable_and_csrf_protected(self):
        bundle = self.manager.establish_local_ui_session(
            cookie_header=None,
            host_header=self.host,
            origin_header=self.origin,
            fetch_site_header="same-origin",
            intent_header=LOCAL_UI_BOOTSTRAP_INTENT,
        )
        self.assertFalse(bundle.resumed)
        self.assertIn("HttpOnly", bundle.cookie)
        self.assertIn("SameSite=Strict", bundle.cookie)
        cookie_pair = bundle.cookie.split(";", 1)[0]
        context = self.manager.authorize_browser(
            cookie_pair,
            method="POST",
            host_header=self.host,
            origin_header=self.origin,
            csrf_header=bundle.csrf_token,
        )
        self.assertEqual(context.session_id, bundle.session_id)
        resumed = self.manager.establish_local_ui_session(
            cookie_header=cookie_pair,
            host_header=self.host,
            origin_header=self.origin,
            fetch_site_header="same-origin",
            intent_header=LOCAL_UI_BOOTSTRAP_INTENT,
        )
        self.assertTrue(resumed.resumed)
        self.assertEqual(resumed.cookie, "")
        self.assertEqual(resumed.session_id, bundle.session_id)
        self.assertEqual(resumed.csrf_token, bundle.csrf_token)
        self.assertEqual(resumed.expires_at, bundle.expires_at)
        self.clock_value[0] = resumed.expires_at - 5
        rotated = self.manager.establish_local_ui_session(
            cookie_header=cookie_pair,
            host_header=self.host,
            origin_header=self.origin,
            fetch_site_header="same-origin",
            intent_header=LOCAL_UI_BOOTSTRAP_INTENT,
        )
        self.assertFalse(rotated.resumed)
        self.assertTrue(rotated.cookie)
        self.assertNotEqual(rotated.session_id, bundle.session_id)
        self.assertGreater(rotated.expires_at, resumed.expires_at)
        with self.assertRaises(AuthorizationError):
            self.manager.authorize_browser(
                cookie_pair,
                method="POST",
                host_header=self.host,
                origin_header=self.origin,
                csrf_header="wrong",
            )
        self.clock_value[0] = 1031
        with self.assertRaises(AuthorizationError) as expired:
            self.manager.authorize_browser(
                cookie_pair,
                method="GET",
                host_header=self.host,
                origin_header=None,
            )
        self.assertEqual(expired.exception.code, "session_expired")

    def test_automatic_local_ui_session_requires_exact_first_party_metadata(self):
        base = {
            "cookie_header": None,
            "host_header": self.host,
            "origin_header": self.origin,
            "fetch_site_header": "same-origin",
            "intent_header": LOCAL_UI_BOOTSTRAP_INTENT,
        }
        cases = (
            ("host", {"host_header": "127.0.0.1:9999"}, "invalid_host"),
            ("missing_origin", {"origin_header": None}, "origin_required"),
            ("wrong_origin", {"origin_header": "http://127.0.0.1:9999"}, "invalid_origin"),
            ("missing_fetch_site", {"fetch_site_header": None}, "bootstrap_unavailable"),
            ("cross_site", {"fetch_site_header": "cross-site"}, "bootstrap_unavailable"),
            ("missing_intent", {"intent_header": None}, "bootstrap_unavailable"),
            ("wrong_intent", {"intent_header": "first-party-ui-v0"}, "bootstrap_unavailable"),
        )
        for label, changed, code in cases:
            with self.subTest(label=label):
                with self.assertRaises(AuthorizationError) as denied:
                    self.manager.establish_local_ui_session(**dict(base, **changed))
                self.assertEqual(denied.exception.code, code)
        self.assertEqual(LOCAL_UI_BOOTSTRAP_HEADER, "X-Hapa-Bootstrap")
        self.assertEqual(LOCAL_UI_BOOTSTRAP_INTENT, "first-party-ui-v1")

    def test_automatic_local_ui_session_replaces_revoked_or_expired_cookie(self):
        request = {
            "host_header": self.host,
            "origin_header": self.origin,
            "fetch_site_header": "same-origin",
            "intent_header": LOCAL_UI_BOOTSTRAP_INTENT,
        }
        first = self.manager.establish_local_ui_session(
            cookie_header=None, **request
        )
        first_cookie = first.cookie.split(";", 1)[0]
        self.manager.revoke_session(first_cookie)
        after_revoke = self.manager.establish_local_ui_session(
            cookie_header=first_cookie, **request
        )
        self.assertFalse(after_revoke.resumed)
        self.assertNotEqual(after_revoke.session_id, first.session_id)

        expired_cookie = after_revoke.cookie.split(";", 1)[0]
        self.clock_value[0] = after_revoke.expires_at + 1
        after_expiry = self.manager.establish_local_ui_session(
            cookie_header=expired_cookie, **request
        )
        self.assertFalse(after_expiry.resumed)
        self.assertNotEqual(after_expiry.session_id, after_revoke.session_id)

    def test_exact_loopback_host_origin_and_no_url_credentials(self):
        self.assertEqual(require_literal_loopback("127.0.0.1"), "127.0.0.1")
        with self.assertRaises(AuthorizationError):
            require_literal_loopback("localhost")
        with self.assertRaises(AuthorizationError):
            validate_request_origin(
                "evil.example:8893", self.origin, require_origin=True
            )
        with self.assertRaises(AuthorizationError):
            validate_request_origin(
                self.host, "http://evil.example:8893", require_origin=True
            )
        reject_credentials_in_target("/v1/cards?limit=5")
        with self.assertRaises(AuthorizationError):
            reject_credentials_in_target("/v1/cards?token=secret")


if __name__ == "__main__":
    unittest.main()
