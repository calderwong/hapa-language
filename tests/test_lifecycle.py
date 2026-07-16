import json
import http.server
import hashlib
import hmac
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hapa_language import lifecycle


class ManagedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"

    def tearDown(self):
        try:
            lifecycle.stop(self.state_root)
        except Exception:
            pass
        self.temporary.cleanup()

    def test_launch_status_automatic_browser_session_and_graceful_stop(self):
        launched = lifecycle.launch(state_root=self.state_root, port=0)
        self.assertTrue(launched["ok"])
        self.assertEqual(launched["status"], "running")
        self.assertTrue(launched["managed"])
        self.assertEqual(launched["readiness"], "ready")
        self.assertEqual(
            launched["browser_session_bootstrap"], "automatic_same_origin"
        )
        self.assertFalse(launched["manual_bootstrap_required"])
        self.assertNotIn("bootstrap", launched)
        self.assertNotIn("?", launched["url"])
        self.assertNotIn("#", launched["url"])

        receipt_path = self.state_root / "runtime" / "server.json"
        details = receipt_path.lstat()
        self.assertTrue(stat.S_ISREG(details.st_mode))
        self.assertEqual(stat.S_IMODE(details.st_mode), 0o600)
        receipt_text = receipt_path.read_text(encoding="utf-8")
        receipt = json.loads(receipt_text)
        self.assertNotIn("bootstrap", receipt)
        self.assertNotIn("csrf", receipt)
        self.assertNotIn("session", receipt)

        status = lifecycle.status(self.state_root)
        self.assertTrue(status["ok"])
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["instance_id"], receipt["instance_id"])

        renewed = lifecycle.bootstrap(self.state_root)
        self.assertTrue(renewed["ok"])
        self.assertEqual(
            renewed["browser_session_bootstrap"], "automatic_same_origin"
        )
        self.assertFalse(renewed["manual_bootstrap_required"])
        self.assertNotIn("bootstrap", renewed)

        stopped = lifecycle.stop(self.state_root)
        self.assertTrue(stopped["ok"])
        self.assertEqual(stopped["status"], "stopped")
        self.assertFalse(receipt_path.exists())
        self.assertEqual(lifecycle.status(self.state_root)["status"], "stopped")
        already = lifecycle.stop(self.state_root)
        self.assertTrue(already["ok"])
        self.assertTrue(already["already_stopped"])

    def test_selected_state_root_symlink_is_rejected_before_receipt_or_secret_access(self):
        real = Path(self.temporary.name) / "real"
        real.mkdir()
        selected = Path(self.temporary.name) / "selected"
        selected.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "state root is unsafe"):
            lifecycle.status(selected)
        self.assertEqual(list(real.iterdir()), [])

    def test_unverified_stale_listener_never_receives_bearer_authority(self):
        captured = []

        class CaptureHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                headers = dict(self.headers.items())
                captured.append(headers)
                reflected = json.dumps(
                    {
                        "ok": True,
                        "proof": headers.get("X-Hapa-Challenge"),
                        "headers": headers,
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reflected)))
                self.end_headers()
                self.wfile.write(reflected)

            def log_message(self, _format, *args):
                pass

        listener = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
        thread = threading.Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            lifecycle._write_receipt(
                self.state_root,
                {
                    "schema_version": lifecycle.RUNTIME_SCHEMA,
                    "instance_id": "urn:hapa:language:server:stale",
                    "pid": os.getpid(),
                    "host": "127.0.0.1",
                    "port": listener.server_address[1],
                    "started_at": "2026-07-15T00:00:00Z",
                },
            )
            result = lifecycle.status(self.state_root)
            self.assertEqual(result["status"], "instance_unverified")
            self.assertTrue(captured)
            self.assertTrue(
                all("Authorization" not in headers for headers in captured)
            )
        finally:
            listener.shutdown()
            listener.server_close()

    def test_repair_compares_under_lock_and_cannot_delete_replacement_receipt(self):
        old = {
            "schema_version": lifecycle.RUNTIME_SCHEMA,
            "instance_id": "urn:hapa:language:server:old",
            "pid": 99999998,
            "host": "127.0.0.1",
            "port": 8893,
            "started_at": "2026-07-15T00:00:00Z",
        }
        new = dict(old)
        new["instance_id"] = "urn:hapa:language:server:new"
        lifecycle._write_receipt(self.state_root, old)
        real_open = lifecycle._open_runtime_lock

        def replace_then_lock(root, *, nonblocking):
            lifecycle._write_receipt(self.state_root, new)
            return real_open(root, nonblocking=nonblocking)

        with mock.patch(
            "hapa_language.lifecycle._open_runtime_lock",
            side_effect=replace_then_lock,
        ):
            result = lifecycle.repair(self.state_root)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "repair_raced_live_worker")
        self.assertEqual(lifecycle._read_receipt(self.state_root), new)

    def test_probe_and_bearer_share_one_verified_http_connection(self):
        instance_id = "urn:hapa:language:server:single-connection"
        receipt = {
            "instance_id": instance_id,
            "host": "127.0.0.1",
            "port": 8893,
        }

        class Response:
            def __init__(self, status, payload):
                self.status = status
                self.payload = payload

            def read(self):
                return json.dumps(self.payload).encode("utf-8")

        class Connection:
            def __init__(self):
                self.sock = object()
                self.requests = []
                self.responses = []
                self.closed = False

            def request(self, method, path, body=None, headers=None):
                headers = dict(headers or {})
                self.requests.append((method, path, body, headers))
                if path == "/runtime/instance":
                    challenge = headers["X-Hapa-Challenge"]
                    proof = hmac.new(
                        instance_id.encode("utf-8"),
                        challenge.encode("ascii"),
                        hashlib.sha256,
                    ).hexdigest()
                    self.responses.append(Response(200, {"ok": True, "proof": proof}))
                else:
                    self.responses.append(
                        Response(200, {"ok": True, "instance_id": instance_id})
                    )

            def getresponse(self):
                return self.responses.pop(0)

            def close(self):
                self.closed = True

        connection = Connection()
        factory = mock.Mock(return_value=connection)
        with mock.patch(
            "hapa_language.lifecycle.http.client.HTTPConnection", factory
        ), mock.patch(
            "hapa_language.lifecycle.load_or_create_bearer_token",
            return_value="owner-bearer",
        ):
            result = lifecycle._verified_request(
                self.state_root, receipt, "GET", "/v1/server/status"
            )

        self.assertTrue(result["ok"])
        factory.assert_called_once_with("127.0.0.1", 8893, timeout=2)
        self.assertEqual(
            [row[1] for row in connection.requests],
            ["/runtime/instance", "/v1/server/status"],
        )
        self.assertNotIn("Authorization", connection.requests[0][3])
        self.assertEqual(
            connection.requests[1][3]["Authorization"], "Bearer owner-bearer"
        )
        self.assertTrue(connection.closed)

    def test_closed_probe_connection_never_reconnects_or_loads_bearer(self):
        instance_id = "urn:hapa:language:server:closed-after-proof"
        receipt = {
            "instance_id": instance_id,
            "host": "127.0.0.1",
            "port": 8893,
        }

        class ClosingResponse:
            status = 200

            def __init__(self, connection, proof):
                self.connection = connection
                self.proof = proof

            def read(self):
                self.connection.sock = None
                return json.dumps({"ok": True, "proof": self.proof}).encode(
                    "utf-8"
                )

        class ClosingConnection:
            def __init__(self):
                self.sock = object()
                self.requests = []
                self.response = None

            def request(self, method, path, body=None, headers=None):
                self.requests.append((method, path, dict(headers or {})))
                challenge = headers["X-Hapa-Challenge"]
                proof = hmac.new(
                    instance_id.encode("utf-8"),
                    challenge.encode("ascii"),
                    hashlib.sha256,
                ).hexdigest()
                self.response = ClosingResponse(self, proof)

            def getresponse(self):
                return self.response

            def close(self):
                pass

        connection = ClosingConnection()
        factory = mock.Mock(return_value=connection)
        token_loader = mock.Mock(return_value="must-not-load")
        with mock.patch(
            "hapa_language.lifecycle.http.client.HTTPConnection", factory
        ), mock.patch(
            "hapa_language.lifecycle.load_or_create_bearer_token", token_loader
        ):
            with self.assertRaises(lifecycle._InstanceUnverified):
                lifecycle._verified_request(
                    self.state_root, receipt, "GET", "/v1/server/status"
                )
        factory.assert_called_once()
        token_loader.assert_not_called()
        self.assertEqual(len(connection.requests), 1)
        self.assertNotIn("Authorization", connection.requests[0][2])


if __name__ == "__main__":
    unittest.main()
