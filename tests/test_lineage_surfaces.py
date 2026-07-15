import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.service import HapaLanguageService, LINEAGE_ACTION_COMMAND_SCHEMA


ROOT = Path(__file__).resolve().parents[1]


class SurfaceSigner:
    key_id = "test:lineage-surface-origin"

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return "test-signature:" + message.decode("ascii")

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and signature == self.sign(message)


class LineageSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.temporary.name,
            identity_signer=SurfaceSigner(),
            sync_runtime=None,
        )
        self.server = create_server(port=0, service=self.service)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.bearer = "Bearer " + self.server.api_token

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, key=None, authorized=True):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        headers = {"Host": self.host}
        if authorized:
            headers["Authorization"] = self.bearer
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, json.loads(raw)

    def cli(self, *arguments):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch("hapa_language.cli._service", return_value=self.service):
            code = cli_main(
                list(arguments),
                stdin=io.StringIO(),
                stdout=stdout,
                stderr=stderr,
            )
        rendered = stdout.getvalue() or stderr.getvalue()
        return code, json.loads(rendered)

    def fork_command(self, digest):
        workbench = self.service.lineage_conflicts()
        root = next(
            ref
            for ref in workbench["available_artifact_refs"]
            if ref["artifact_kind"] == "card_manifest"
        )
        return {
            "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
            "action": "fork",
            "actor_id": "actor:surface",
            "card_id": root["artifact_id"],
            "card_version": root["version"],
            "inputs": [root],
            "result": {
                "artifact_kind": root["artifact_kind"],
                "artifact_id": "urn:hapa:language:surface-branch",
                "version": "1.0.0",
                "digest": digest * 64,
            },
            "expected_projection_digest": workbench["projection_digest"],
        }

    def test_routes_are_protected_and_api_exposes_list_detail_action_publish_trust(self):
        self.assertEqual(
            self.request(
                "GET", "/v1/lineage/conflicts", authorized=False
            )[0],
            401,
        )
        routes = self.request("GET", "/v1/routes")[1]["routes"]
        inventory = {(item["method"], item["path"]) for item in routes}
        for route in (
            ("GET", "/v1/lineage/conflicts"),
            ("GET", "/v1/lineage/conflicts/{artifact_id}"),
            ("GET", "/v1/lineage/actions"),
            ("POST", "/v1/lineage/actions"),
            ("POST", "/v1/lineage/publish"),
            ("GET", "/v1/lineage/trust"),
            ("POST", "/v1/lineage/trust"),
        ):
            self.assertIn(route, inventory)

        command = self.fork_command("3")
        created_status, created = self.request(
            "POST", "/v1/lineage/actions", command, "surface-action"
        )
        self.assertEqual(created_status, 200)
        self.assertEqual(created["record"]["custody_state"], "local_private")
        actions = self.request("GET", "/v1/lineage/actions")[1]
        self.assertEqual(actions["count"], 1)
        artifact_id = command["result"]["artifact_id"]
        detail = self.request(
            "GET", "/v1/lineage/conflicts/" + quote(artifact_id, safe="")
        )[1]
        self.assertEqual(detail["artifact_id"], artifact_id)
        self.assertEqual(len(detail["actions"]), 1)

        published = self.request(
            "POST",
            "/v1/lineage/publish",
            {
                "action_id": created["record"]["action_id"],
                "expected_version": 1,
                "mode": "queue",
            },
            "surface-publish",
        )[1]
        self.assertEqual(published["status"], "queued")
        self.assertEqual(
            published["record"]["custody_state"], "local_unacknowledged"
        )

        trusted = self.request(
            "POST",
            "/v1/lineage/trust",
            {
                "key_id": "peer:surface-key",
                "state": "trusted",
                "reason_code": "manual_review",
                "expected_version": 0,
            },
            "surface-trust",
        )[1]
        self.assertEqual(trusted["trust"]["state"], "trusted")
        self.assertEqual(
            self.request("GET", "/v1/lineage/trust")[1]["count"], 1
        )

    def test_cli_has_read_and_mutation_parity(self):
        command = self.fork_command("4")
        code, created = self.cli(
            "lineage",
            "act",
            "--json",
            json.dumps(command, separators=(",", ":")),
            "--idempotency-key",
            "cli-lineage-action",
        )
        self.assertEqual(code, 0)
        self.assertEqual(created["record"]["custody_state"], "local_private")
        code, actions = self.cli("lineage", "actions")
        self.assertEqual(code, 0)
        self.assertEqual(actions, self.service.lineage_actions())
        code, detail = self.cli(
            "lineage", "conflict", command["result"]["artifact_id"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(detail["artifact_id"], command["result"]["artifact_id"])
        code, published = self.cli(
            "lineage",
            "publish",
            "--json",
            json.dumps(
                {
                    "action_id": created["record"]["action_id"],
                    "expected_version": 1,
                    "mode": "queue",
                },
                separators=(",", ":"),
            ),
            "--idempotency-key",
            "cli-lineage-publish",
        )
        self.assertEqual(code, 0)
        self.assertEqual(published["status"], "queued")
        code, trusted = self.cli(
            "lineage",
            "trust",
            "--json",
            json.dumps(
                {
                    "key_id": "peer:cli-key",
                    "state": "blocked",
                    "reason_code": "key_review_failed",
                    "expected_version": 0,
                },
                separators=(",", ":"),
            ),
            "--idempotency-key",
            "cli-lineage-trust",
        )
        self.assertEqual(code, 0)
        self.assertEqual(trusted["trust"]["state"], "blocked")

    def test_api_errors_are_minimized_and_rejections_do_not_write(self):
        command = self.fork_command("5")
        before = (
            len(self.service.storage.events("private")),
            len(self.service.storage.events("public")),
        )
        command["actor_id"] = "HAPA_PRIVATE_CANARY_SURFACE"
        status, denied = self.request(
            "POST", "/v1/lineage/actions", command, "surface-private-denied"
        )
        self.assertEqual(status, 400)
        rendered = json.dumps(denied)
        self.assertNotIn("HAPA_PRIVATE_CANARY_SURFACE", rendered)
        self.assertEqual(
            (
                len(self.service.storage.events("private")),
                len(self.service.storage.events("public")),
            ),
            before,
        )


if __name__ == "__main__":
    unittest.main()
