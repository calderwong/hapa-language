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

    def exchange(self):
        bootstrap = self.server.create_bootstrap()
        status, headers, payload = self.request(
            "POST",
            "/session/exchange",
            {"bootstrap": bootstrap},
            {"Origin": self.origin},
        )
        self.assertEqual(status, 200)
        return bootstrap, headers["Set-Cookie"].split(";", 1)[0], payload["csrf_token"]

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
        self.assertEqual(self.request("GET", "/capabilities")[0], 401)
        self.assertEqual(self.request("GET", "/v1/cards")[0], 401)

    def test_bearer_and_one_time_same_origin_session_authorize_reads(self):
        bearer = {"Authorization": "Bearer " + self.server.api_token}
        status, _headers, payload = self.request("GET", "/v1/cards", headers=bearer)
        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 10)
        bootstrap, cookie, _csrf = self.exchange()
        self.assertEqual(
            self.request("GET", "/capabilities", headers={"Cookie": cookie})[0], 200
        )
        replay = self.request(
            "POST",
            "/session/exchange",
            {"bootstrap": bootstrap},
            {"Origin": self.origin},
        )
        self.assertEqual(replay[0], 401)
        self.assertNotIn(bootstrap, json.dumps(replay[2]))

    def test_host_origin_url_credentials_and_csrf_are_denied(self):
        self.assertEqual(
            self.request("GET", "/health", headers={"Host": "evil.example"})[0], 403
        )
        self.assertEqual(self.request("GET", "/health?token=secret")[0], 400)
        self.assertEqual(
            self.request("GET", "/health", headers={"Origin": "http://evil.example"})[0],
            403,
        )
        _bootstrap, cookie, csrf = self.exchange()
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
                "/session/exchange",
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
            "/session/exchange",
            b"not-json",
            {"Origin": self.origin, "Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(payload["error"]["code"], "json_content_type_required")


if __name__ == "__main__":
    unittest.main()
