import http.client
import json
import tempfile
import threading
import unittest

from hapa_language.api import MAX_REQUEST_BODY, create_server


class WebSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.origin = "http://" + self.host

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=2
        )
        request_headers = {"Host": self.host}
        request_headers.update(headers or {})
        encoded = body
        if isinstance(body, dict):
            encoded = json.dumps(body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = (response.status, dict(response.getheaders()), json.loads(raw))
        connection.close()
        return result

    def bootstrap_session(self, *, cookie=None, headers=None):
        request_headers = {
            "Origin": self.origin,
            "Sec-Fetch-Site": "same-origin",
            "X-Hapa-Bootstrap": "first-party-ui-v1",
        }
        if cookie:
            request_headers["Cookie"] = cookie
        request_headers.update(headers or {})
        status, headers, payload = self.request(
            "POST",
            "/session/bootstrap",
            headers=request_headers,
        )
        self.assertEqual(status, 200)
        session_cookie = (
            headers["Set-Cookie"].split(";", 1)[0]
            if "Set-Cookie" in headers
            else cookie
        )
        return session_cookie, payload["csrf_token"], headers, payload

    def request_raw(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=2)
        connection.request("GET", path, headers={"Host": self.host})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_neoblade_shell_is_served_with_local_asset_csp(self):
        status, headers, body = self.request_raw("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Hapa Language", body)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("media-src 'self' blob:", headers["Content-Security-Policy"])
        self.assertEqual(
            headers["Permissions-Policy"],
            "camera=(), microphone=(self), geolocation=()",
        )
        self.assertFalse(any(name.lower().startswith("access-control-") for name in headers))
        self.assertEqual(self.request_raw("/styles.css")[0], 200)
        self.assertEqual(self.request_raw("/app.js")[0], 200)
        status, headers, body = self.request_raw("/?bootstrap=obsolete-value")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(body, b"")

    def test_only_health_is_public_and_security_headers_are_universal(self):
        status, headers, payload = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["Cross-Origin-Opener-Policy"], "same-origin")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertEqual(
            headers["Permissions-Policy"],
            "camera=(), microphone=(self), geolocation=()",
        )
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertFalse(any(name.lower().startswith("access-control-") for name in headers))
        capabilities = self.request("GET", "/capabilities")
        cards = self.request("GET", "/v1/cards")
        self.assertEqual(capabilities[0], 401)
        self.assertEqual(cards[0], 401)
        self.assertEqual(capabilities[2]["stage"], "auth")
        self.assertEqual(cards[2]["stage"], "auth")

    def test_review_edition_is_protected_read_only_and_matches_service(self):
        self.assertEqual(self.request("GET", "/v1/review-edition")[0], 401)
        cookie, _csrf, _headers, _payload = self.bootstrap_session()
        status, _headers, payload = self.request("GET", "/v1/review-edition", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(payload, self.server.service.review_edition())
        for path in ("/review-edition", "/review-edition.js", "/review-edition.css"):
            status, headers, _body = self.request_raw(path)
            self.assertEqual(status, 200)
            self.assertIn("script-src 'self'", headers["Content-Security-Policy"])

    def test_discovery_is_protected_bounded_and_empty_truthful(self):
        self.assertEqual(self.request("GET", "/v1/discovery-targets")[0],401)
        cookie,_,_,_=self.bootstrap_session()
        status,_,payload=self.request("GET", "/v1/discovery-targets",headers={"Cookie":cookie})
        self.assertEqual(status,200)
        self.assertEqual(payload['status'],'unavailable')
        for suffix in ('?limit=x','?language=en&language=it','?unexpected=x'):
            self.assertEqual(self.request('GET','/v1/discovery-targets'+suffix,headers={'Cookie':cookie})[0],400)
        for path in ('/discovery','/discovery.js','/discovery.css'):
            self.assertEqual(self.request_raw(path)[0],200)

    def test_bearer_and_automatic_same_origin_session_authorize_reads(self):
        bearer = {"Authorization": "Bearer " + self.server.api_token}
        status, _headers, payload = self.request("GET", "/v1/cards", headers=bearer)
        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 10)
        cookie, csrf, response_headers, created = self.bootstrap_session()
        self.assertEqual(created["session_state"], "created")
        self.assertEqual(created["auth_method"], "same_origin_session")
        self.assertIn("HttpOnly", response_headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", response_headers["Set-Cookie"])
        self.assertEqual(
            self.request("GET", "/capabilities", headers={"Cookie": cookie})[0], 200
        )
        resumed_cookie, resumed_csrf, resumed_headers, resumed = self.bootstrap_session(
            cookie=cookie
        )
        self.assertEqual(resumed_cookie, cookie)
        self.assertEqual(resumed_csrf, csrf)
        self.assertEqual(resumed["session_state"], "resumed")
        self.assertNotIn("Set-Cookie", resumed_headers)

    def test_automatic_session_requires_zero_body_and_exact_first_party_metadata(self):
        base = {
            "Origin": self.origin,
            "Sec-Fetch-Site": "same-origin",
            "X-Hapa-Bootstrap": "first-party-ui-v1",
        }
        cases = (
            ("missing_origin", {"Sec-Fetch-Site": "same-origin", "X-Hapa-Bootstrap": "first-party-ui-v1"}, "origin_required"),
            ("wrong_origin", dict(base, Origin="http://127.0.0.1:9999"), "invalid_origin"),
            ("missing_fetch_site", {"Origin": self.origin, "X-Hapa-Bootstrap": "first-party-ui-v1"}, "bootstrap_unavailable"),
            ("cross_site", dict(base, **{"Sec-Fetch-Site": "cross-site"}), "bootstrap_unavailable"),
            ("missing_intent", {"Origin": self.origin, "Sec-Fetch-Site": "same-origin"}, "bootstrap_unavailable"),
            ("wrong_intent", dict(base, **{"X-Hapa-Bootstrap": "first-party-ui-v0"}), "bootstrap_unavailable"),
        )
        for label, headers, code in cases:
            with self.subTest(label=label):
                status, _response_headers, payload = self.request(
                    "POST", "/session/bootstrap", headers=headers
                )
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], code)
        status, _headers, payload = self.request(
            "POST", "/session/bootstrap", {}, base
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_bootstrap_request")

    def test_host_origin_url_credentials_and_csrf_are_denied(self):
        self.assertEqual(
            self.request("GET", "/health", headers={"Host": "evil.example"})[0], 403
        )
        self.assertEqual(self.request("GET", "/health?token=secret")[0], 400)
        self.assertEqual(
            self.request("GET", "/health", headers={"Origin": "http://evil.example"})[0],
            403,
        )
        cookie, csrf, _headers, _payload = self.bootstrap_session()
        mutation_headers = {"Cookie": cookie, "Origin": self.origin}
        self.assertEqual(
            self.request("POST", "/v1/cards", {}, mutation_headers)[0], 403
        )
        mutation_headers["X-Hapa-CSRF"] = csrf
        self.assertEqual(
            self.request("POST", "/v1/cards", {}, mutation_headers)[0], 405
        )

    def test_protocol_smuggling_oversize_and_non_json_are_rejected(self):
        self.assertEqual(self.request("OPTIONS", "/health")[0], 405)
        self.assertEqual(
            self.request("GET", "/health", headers={"Transfer-Encoding": "chunked"})[0],
            400,
        )
        self.assertEqual(
            self.request(
                "POST",
                "/session/bootstrap",
                headers={
                    "Origin": self.origin,
                    "Content-Type": "application/json",
                    "Content-Length": str(MAX_REQUEST_BODY + 1),
                },
            )[0],
            413,
        )
        status, _headers, payload = self.request(
            "POST",
            "/session/bootstrap",
            b"not-json",
            {"Origin": self.origin, "Content-Type": "text/plain"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_bootstrap_request")


if __name__ == "__main__":
    unittest.main()
