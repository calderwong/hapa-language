import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.api import create_server
from hapa_language.cli import main
from hapa_language.service import HapaLanguageService


class DeterministicSyncRuntime:
    def dispatch(self, action, command=None):
        value = dict(command or {})
        base = {"ok": True, "action": "sync.%s" % action}
        if action == "status":
            return {
                **base,
                "available": True,
                "status": "available",
                "runtime_status": "available",
                "state": "idle",
                "acknowledged": False,
                "pending_count": 0,
                "doctor": self.dispatch("doctor"),
            }
        if action == "doctor":
            return {
                **base,
                "available": True,
                "status": "available",
                "protocol": "hapa.language.hypercore-sidecar.v1",
            }
        if action == "init":
            return {
                **base,
                "status": "ready",
                "idempotent": False,
                "feed_id": value["feed_id"],
                "feed_type": value["feed_type"],
                "feed_key": "a" * 64,
                "feed_length": 1,
                "declaration": {"feed_id": value["feed_id"]},
            }
        if action == "catalog":
            return {
                **base,
                "status": "selected",
                "truth_state": "unverified_selection_preview",
                "entry_count": 0,
                "entries": [],
                "selections": [],
                "acknowledged": False,
            }
        if action in {"select", "pull"}:
            return {
                **base,
                "status": "complete",
                "sparse": True,
                "resumed": False,
                "selections": [],
                "local_feed_keys": [],
                "transfer_receipts": [],
                "acknowledged": False,
                "publication_state": "unchanged",
            }
        if action == "append":
            return {
                **base,
                "status": "acknowledged",
                "acknowledged": True,
                "idempotent": False,
                "receipt": {
                    "feed_key": "a" * 64,
                    "block_index": 1,
                    "feed_length": 2,
                    "event_id": value["event"]["event_id"],
                    "digest": "b" * 64,
                },
                "publication_state": "receipt_not_recorded_by_append_action",
            }
        if action == "verify":
            return {
                **base,
                "status": "verified",
                "feed_id": value.get("feed_id"),
                "feed_key": "a" * 64,
                "feed_length": 1,
                "verified_blocks": [0],
                "missing_blocks": [],
                "unverified_blocks": [],
                "errors": [],
            }
        if action == "inspect":
            return {
                **base,
                "status": "complete",
                "feed_id": value.get("feed_id"),
                "feed_type": "bundle",
                "feed_key": "a" * 64,
                "feed_length": 1,
                "available_blocks": [0],
                "missing_blocks": [],
                "blocks": [],
            }
        if action == "push":
            return {
                **base,
                "status": "acknowledged",
                "state": "acknowledged",
                "acknowledged": True,
                "idempotent": False,
                "receipt": {
                    "feed_key": "a" * 64,
                    "block_index": 1,
                    "feed_length": 2,
                    "event_id": value["event_id"],
                    "digest": "b" * 64,
                },
            }
        raise AssertionError("unexpected action " + action)

    def plan(self, action, command):
        return {
            "ok": True,
            "action": "sync.%s" % action,
            "dry_run": True,
            "status": "validated_not_applied",
            "truth_state": "no_feed_replica_or_custody_mutation",
            "plan": {"field_count": len(command)},
        }


class FailingSyncRuntime:
    def dispatch(self, _action, _command=None):
        raise RuntimeError(
            "/Users/example/private/HAPA_PRIVATE_CANARY_MUST_NOT_ESCAPE"
        )

    def plan(self, _action, _command):
        return self.dispatch("plan")


class SyncSurfaceParityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.api_root = root / "api"
        self.cli_root = root / "cli"
        self.api_service = HapaLanguageService(
            state_root=self.api_root, sync_runtime=DeterministicSyncRuntime()
        )
        self.cli_service = HapaLanguageService(
            state_root=self.cli_root, sync_runtime=DeterministicSyncRuntime()
        )
        self.server = create_server(
            port=0, state_root=self.api_root, service=self.api_service
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.bearer = "Bearer " + self.server.api_token

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def api(self, method, path, body=None, key=None, *, authorized=True):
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
        result = json.loads(response.read())
        connection.close()
        return response.status, result

    def cli(self, *arguments):
        output = io.StringIO()
        errors = io.StringIO()
        with mock.patch("hapa_language.cli._service", return_value=self.cli_service):
            code = main(arguments, stdout=output, stderr=errors, stdin=io.StringIO())
        rendered = output.getvalue() or errors.getvalue()
        return code, json.loads(rendered)

    def test_status_doctor_and_all_action_results_have_api_cli_parity(self):
        for action in ("status", "doctor"):
            api = self.api("GET", "/v1/sync/%s" % action)
            cli = self.cli("sync", action)
            self.assertEqual(api[0], 200)
            self.assertEqual(cli[0], 0)
            self.assertEqual(api[1], cli[1])

        commands = {
            "init": {"feed_id": "bundle:parity", "feed_type": "bundle"},
            "catalog": {"catalog_event": {}},
            "select": {
                "host": "127.0.0.1",
                "port": 8899,
                "selections": [{"feed_key": "a" * 64, "blocks": [1]}],
            },
            "append": {
                "feed_id": "bundle:parity",
                "event": {"event_id": "event:parity"},
            },
            "verify": {"feed_id": "bundle:parity"},
            "inspect": {"feed_id": "bundle:parity"},
            "push": {"event_id": "event:parity"},
            "pull": {
                "host": "127.0.0.1",
                "port": 8899,
                "selections": [{"feed_key": "a" * 64, "blocks": [1]}],
            },
        }
        mutations = {"init", "select", "append", "push", "pull"}
        for action, command in commands.items():
            key = "parity-" + action if action in mutations else None
            api = self.api(
                "POST", "/v1/sync/%s" % action, command, key
            )
            arguments = ["sync", action, "--json", json.dumps(command)]
            if key is not None:
                arguments.extend(["--idempotency-key", key])
            cli = self.cli(*arguments)
            self.assertEqual(api[0], 200, (action, api))
            self.assertEqual(cli[0], 0, (action, cli))
            self.assertEqual(api[1], cli[1], action)

    def test_mutation_dry_run_and_idempotency_conflict_have_parity(self):
        command = {"feed_id": "bundle:dry", "feed_type": "bundle"}
        api = self.api(
            "POST", "/v1/sync/init", {**command, "dry_run": True}
        )
        cli = self.cli("sync", "init", "--json", json.dumps(command), "--dry-run")
        self.assertEqual(api, (200, cli[1]))
        self.assertEqual(cli[0], 0)

        first_api = self.api(
            "POST", "/v1/sync/init", command, "conflict-key"
        )
        first_cli = self.cli(
            "sync",
            "init",
            "--json",
            json.dumps(command),
            "--idempotency-key",
            "conflict-key",
        )
        self.assertEqual(first_api[0], 200)
        self.assertEqual(first_cli[0], 0)
        changed = {"feed_id": "bundle:changed", "feed_type": "bundle"}
        conflict_api = self.api(
            "POST", "/v1/sync/init", changed, "conflict-key"
        )
        conflict_cli = self.cli(
            "sync",
            "init",
            "--json",
            json.dumps(changed),
            "--idempotency-key",
            "conflict-key",
        )
        self.assertEqual(conflict_api[0], 409)
        self.assertEqual(conflict_cli[0], 1)
        self.assertEqual(conflict_api[1], conflict_cli[1])

    def test_new_routes_are_protected_and_unexpected_failures_are_sanitized(self):
        unauthorized = self.api(
            "GET", "/v1/sync/doctor", authorized=False
        )
        self.assertEqual(unauthorized[0], 401)

        self.server.service.sync_runtime = FailingSyncRuntime()
        self.cli_service.sync_runtime = FailingSyncRuntime()
        api = self.api("GET", "/v1/sync/status")
        cli = self.cli("sync", "status")
        self.assertEqual(api[0], 503)
        self.assertEqual(cli[0], 1)
        self.assertEqual(api[1], cli[1])
        rendered = json.dumps(api[1])
        self.assertNotIn("/Users/example", rendered)
        self.assertNotIn("HAPA_PRIVATE_CANARY", rendered)


if __name__ == "__main__":
    unittest.main()
