import os
import tempfile
import unittest
from pathlib import Path

from hapa_language.auth import (
    AuthManager,
    AuthorizationError,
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
            bootstrap_ttl_seconds=5,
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

    def test_bootstrap_is_one_time_session_is_signed_and_csrf_protected(self):
        secret = self.manager.create_bootstrap()
        bundle = self.manager.exchange_bootstrap(
            secret, host_header=self.host, origin_header=self.origin
        )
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
        with self.assertRaises(AuthorizationError):
            self.manager.exchange_bootstrap(
                secret, host_header=self.host, origin_header=self.origin
            )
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

