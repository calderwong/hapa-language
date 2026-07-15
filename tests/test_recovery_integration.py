import hashlib
import http.client
import io
import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.api import create_server
from hapa_language.cli import main
from hapa_language.events import canonical_json, sha256_hex
from hapa_language.peer_snapshots import COMMAND_SCHEMA, SNAPSHOT_SCHEMA
from hapa_language.service import HapaLanguageService, RecoveryServiceError


ROOT = Path(__file__).resolve().parents[1]


class ExactDoctorRuntime:
    def __init__(self, *, available=True):
        self.available = available
        self.calls = []

    def dispatch(self, action, command=None):
        self.calls.append((action, dict(command or {})))
        if action == "status":
            return {
                "ok": True,
                "action": "sync.status",
                "available": self.available,
                "status": "available" if self.available else "unavailable",
                "runtime_status": "available" if self.available else "unavailable",
                "acknowledged": False,
            }
        if action != "doctor":
            raise AssertionError("recovery read crossed into sync.%s" % action)
        return {
            "ok": True,
            "action": "sync.doctor",
            "available": self.available,
            "status": "available" if self.available else "unavailable",
        }


def _object(name):
    body = {"artifact_id": name, "value": "value:" + name}
    return {"kind": "card_bundle", "digest": sha256_hex(canonical_json(body)), "body": body}


def _snapshot(version=1):
    item = _object("snapshot:%d" % version)
    return {
        "schema_version": SNAPSHOT_SCHEMA,
        "replica_id": "replica:integration",
        "replica_version": version,
        "source_peer_id": "peer:integration",
        "objects": [item],
        "heads": [item["digest"]],
        "ancestry": [],
        "media": [],
        "custody": {
            "transport": "hypercore",
            "feed_key": "a" * 64,
            "feed_length": version + 1,
            "receipt_digests": [sha256_hex("receipt:%d" % version)],
            "verification_status": "verified",
        },
    }


def _command(record, operation, **extra):
    value = {
        "schema_version": COMMAND_SCHEMA,
        "replica_id": record["replica_id"],
        "expected_replica_version": record["replica_current_version"],
    }
    if operation in {"verify", "materialize", "rebase", "discard"}:
        value["snapshot_digest"] = record["snapshot_digest"]
    value.update(extra)
    return value


def _tree(root):
    rows = []
    for path in sorted(Path(root).rglob("*"), key=lambda item: str(item.relative_to(root))):
        details = path.lstat()
        if stat.S_ISREG(details.st_mode):
            payload = path.read_bytes()
        elif stat.S_ISLNK(details.st_mode):
            payload = os.readlink(path).encode("utf-8")
        else:
            payload = b""
        rows.append((str(path.relative_to(root)), stat.S_IFMT(details.st_mode), stat.S_IMODE(details.st_mode), hashlib.sha256(payload).hexdigest()))
    return rows


class RecoveryServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime = ExactDoctorRuntime()
        self.service = HapaLanguageService(
            state_root=self.temporary.name,
            sync_runtime=self.runtime,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_empty_reads_are_byte_for_byte_nonmutating_and_doctor_only(self):
        before_events = {
            partition: self.service.storage.events(partition)
            for partition in ("private", "public")
        }
        before_tree = _tree(self.temporary.name)
        catalog_digest = self.service._recommendation_catalog_digest

        status = self.service.recovery_status()
        listing = self.service.recovery_snapshots()

        self.assertTrue(status["ok"])
        recovery = status["recovery"]
        self.assertEqual(recovery["counts"], {
            "ready": 0, "unverified": 0, "quarantined": 0,
            "partial-gap": 0, "partial-media": 0, "conflict": 0,
            "discarded": 0, "materialized": 0,
        })
        self.assertEqual(recovery["records"], [])
        self.assertEqual(recovery["context"]["resident"]["status"], "available")
        for name in ("network", "peer", "publication_intent", "peer_acknowledgement"):
            self.assertEqual(recovery["context"][name]["status"], "unknown")
        self.assertFalse(recovery["offline_claims"]["navigator_online_used"])
        self.assertEqual(listing["records"], [])
        self.assertEqual(_tree(self.temporary.name), before_tree)
        self.assertEqual(
            {partition: self.service.storage.events(partition) for partition in ("private", "public")},
            before_events,
        )
        self.assertEqual(self.service._recommendation_catalog_digest, catalog_digest)
        self.assertEqual([name for name, _command in self.runtime.calls], ["doctor", "doctor"])

    def test_current_replica_cas_local_effects_replay_and_stale_error_are_exact(self):
        first = self.service.peer_snapshot_store.store_snapshot(
            _snapshot(1), idempotency_key="store-one", expected_replica_version=0
        )
        second = self.service.peer_snapshot_store.store_snapshot(
            _snapshot(2), idempotency_key="store-two", expected_replica_version=1
        )
        record = self.service.recovery_snapshot(first["snapshot_digest"])["record"]
        self.assertEqual(record["replica_version"], 1)
        self.assertEqual(record["replica_current_version"], 2)
        self.assertEqual(
            record["actions"]["rebase"]["targets"][0]["snapshot_digest"],
            second["snapshot_digest"],
        )
        before_events = [self.service.storage.events(name) for name in ("private", "public")]
        before_catalog = self.service._recommendation_catalog_digest

        verify = _command(record, "verify")
        first_dispatch = self.service.recovery_dispatch("verify", verify, "verify-one")
        replay = self.service.recovery_dispatch("verify", verify, "verify-one")
        self.assertFalse(first_dispatch["dispatch"]["result"]["idempotent"])
        self.assertTrue(replay["dispatch"]["result"]["idempotent"])
        self.assertTrue(first_dispatch["dispatch"]["effects"]["peer_snapshot_command_recorded"])
        self.assertFalse(replay["dispatch"]["effects"]["peer_snapshot_command_recorded"])
        for name, value in first_dispatch["dispatch"]["effects"].items():
            if name != "peer_snapshot_command_recorded":
                self.assertFalse(value, name)

        refreshed = self.service.recovery_snapshot(first["snapshot_digest"])["record"]
        materialized = self.service.recovery_dispatch(
            "materialize", _command(refreshed, "materialize"), "materialize-one"
        )
        self.assertEqual(materialized["dispatch"]["result"]["operation"], "materialize")
        self.assertEqual(
            self.service.recovery_snapshot(first["snapshot_digest"])["record"]["state"],
            "materialized",
        )

        stale = _command(record, "discard")
        stale["expected_replica_version"] = 1
        with self.assertRaises(RecoveryServiceError) as caught:
            self.service.recovery_dispatch("discard", stale, "stale-discard")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.payload["error"]["code"], "replica_version_conflict")
        self.assertTrue(caught.exception.payload["error"]["retryable_after_refresh"])
        self.assertTrue(all(value is False for value in caught.exception.payload["effects"].values()))

        unknown = dict(verify, idempotency_key="body-must-not-override")
        with self.assertRaises(RecoveryServiceError) as caught:
            self.service.recovery_dispatch("verify", unknown, "header-authority")
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.payload["error"]["code"], "command_fields")
        self.assertEqual([self.service.storage.events(name) for name in ("private", "public")], before_events)
        self.assertEqual(self.service._recommendation_catalog_digest, before_catalog)

    def test_runtime_unavailable_never_hides_local_recovery_routes(self):
        with tempfile.TemporaryDirectory() as state:
            service = HapaLanguageService(
                state_root=state,
                sync_runtime=ExactDoctorRuntime(available=False),
            )
            routes = {
                (item["method"], item["path"]): item["status"]
                for item in service.routes()["routes"]
            }
            recovery_paths = [
                key for key in routes
                if key[1] == "/v1/sync/materialize"
                or "/v1/sync/recovery" in key[1]
                or "/v1/sync/snapshots" in key[1]
            ]
            self.assertEqual(len(recovery_paths), 8)
            self.assertTrue(all(routes[key] == "available" for key in recovery_paths))
            self.assertEqual(service.recovery_status()["recovery"]["context"]["resident"]["status"], "unavailable")


class RecoverySurfaceParityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.api_service = HapaLanguageService(state_root=root / "api", sync_runtime=ExactDoctorRuntime())
        self.cli_service = HapaLanguageService(state_root=root / "cli", sync_runtime=ExactDoctorRuntime())
        self.api_receipt = self.api_service.peer_snapshot_store.store_snapshot(
            _snapshot(), idempotency_key="store", expected_replica_version=0
        )
        self.cli_receipt = self.cli_service.peer_snapshot_store.store_snapshot(
            _snapshot(), idempotency_key="store", expected_replica_version=0
        )
        self.server = create_server(port=0, service=self.api_service, state_root=root / "api")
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
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=3)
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
        payload = json.loads(response.read())
        connection.close()
        return response.status, payload

    def cli(self, *arguments):
        output = io.StringIO()
        errors = io.StringIO()
        with mock.patch("hapa_language.cli._service", return_value=self.cli_service):
            code = main(arguments, stdin=io.StringIO(), stdout=output, stderr=errors)
        return code, json.loads(output.getvalue() or errors.getvalue())

    def test_api_cli_reads_and_exact_verify_have_parity(self):
        digest = self.api_receipt["snapshot_digest"]
        self.assertEqual(digest, self.cli_receipt["snapshot_digest"])
        pairs = (
            (self.api("GET", "/v1/sync/recovery"), self.cli("sync", "recovery", "status")),
            (self.api("GET", "/v1/sync/snapshots"), self.cli("sync", "recovery", "list")),
            (self.api("GET", "/v1/sync/snapshots/" + digest), self.cli("sync", "recovery", "show", digest)),
        )
        for api, cli in pairs:
            self.assertEqual(api[0], 200)
            self.assertEqual(cli[0], 0)
            self.assertEqual(api[1], cli[1])

        record = pairs[-1][0][1]["record"]
        command = _command(record, "verify")
        api = self.api("POST", "/v1/sync/snapshots/verify", command, "surface-verify")
        cli = self.cli(
            "sync", "recovery", "verify", "--json", json.dumps(command),
            "--idempotency-key", "surface-verify",
        )
        self.assertEqual(api, (200, cli[1]))
        self.assertEqual(cli[0], 0)
        self.assertEqual(
            api[1]["dispatch"]["effects"],
            {
                "peer_snapshot_command_recorded": True,
                "sync_started": False,
                "network_attempted": False,
                "recommendations_changed": False,
                "learner_ledger_changed": False,
                "publication_intent_changed": False,
                "peer_acknowledgement_changed": False,
            },
        )

    def test_auth_header_authority_errors_and_cli_dry_run_are_closed(self):
        self.assertEqual(self.api("GET", "/v1/sync/recovery", authorized=False)[0], 401)
        digest = self.api_receipt["snapshot_digest"]
        record = self.api_service.recovery_snapshot(digest)["record"]
        command = _command(record, "verify")
        missing = self.api("POST", "/v1/sync/snapshots/verify", command)
        self.assertEqual(missing[0], 400)
        self.assertEqual(missing[1]["error"]["code"], "idempotency_key_required")
        override = self.api(
            "POST", "/v1/sync/snapshots/verify",
            dict(command, idempotency_key="body-key"), "header-key",
        )
        self.assertEqual(override[0], 400)
        self.assertEqual(override[1]["error"]["code"], "command_fields")
        self.assertTrue(all(value is False for value in override[1]["effects"].values()))

        before = _tree(self.cli_service.state_root / "peer-snapshots")
        planned = self.cli(
            "sync", "recovery", "verify", "--json", json.dumps(command), "--dry-run"
        )
        self.assertEqual(planned[0], 0)
        self.assertTrue(planned[1]["dry_run"])
        self.assertEqual(planned[1]["status"], "validated_not_applied")
        self.assertEqual(_tree(self.cli_service.state_root / "peer-snapshots"), before)


class RecoveryBrowserModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")

    def test_model_commands_stable_keys_and_changed_cas_are_executable(self):
        source = self.js.split("\n(function () {", 1)[0]
        harness = source + r'''
const d = "a".repeat(64), t = "b".repeat(64);
const raw = {
  snapshot_digest:d, replica_id:"replica:model", replica_version:1, replica_current_version:2,
  source_peer_id:"peer:model", state:"ready", conditions:["ready"], record_digest:"c".repeat(64),
  truth:{local_committed_bytes:"present",byte_integrity:"validated_on_this_read",custody_verification:"verified",local_verification:"not_verified",materialized_reconstruction:"not_materialized",publication_intent:"unknown",peer_acknowledgement:"unknown"},
  labels:{gaps:[],missing_media:[],heads:[{digest:d,label:"Selected head: sha256:"+d}]},
  actions:{verify:{eligible:true,effect:"local_trust_state_only"},materialize:{eligible:false,effect:"local_reconstruction_state_only"},retry:{eligible:false,effect:"record_local_retry_only",requires_prior_operation:true},rebase:{eligible:true,effect:"record_local_rebase_only",targets:[{snapshot_digest:t,replica_version:2,label:"Retained rebase target: sha256:"+t}]},discard:{eligible:true,effect:"local_workflow_state_only_bytes_retained"}},
  raw_transcript:"HAPA_PRIVATE_CANARY_RECOVERY"
};
(async () => {
  const record = HapaRecovery.record(raw);
  const verify = HapaRecovery.command(record,"verify",{});
  const stale = HapaRecovery.command(record,"verify",{stale:true});
  const rebase = HapaRecovery.command(record,"rebase",{targetSnapshotDigest:t});
  const retry = HapaRecovery.command(record,"retry",{priorOperationId:"urn:hapa:language:peer-operation:"+d});
  const keyA = await HapaRecovery.key("verify",verify);
  const keyB = await HapaRecovery.key("verify",JSON.parse(JSON.stringify(verify)));
  const changed = {...verify,expected_replica_version:3};
  const keyChanged = await HapaRecovery.key("verify",changed);
  process.stdout.write(JSON.stringify({record,verify,stale,rebase,retry,keyA,keyB,keyChanged}));
})().catch((error) => { console.error(error); process.exit(1); });
'''
        result = subprocess.run(["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        model = json.loads(result.stdout)
        self.assertEqual(model["verify"]["expected_replica_version"], 2)
        self.assertIsNone(model["stale"])
        self.assertEqual(model["rebase"]["target_snapshot_digest"], "b" * 64)
        self.assertTrue(model["retry"]["prior_operation_id"].startswith("urn:hapa:language:peer-operation:"))
        self.assertEqual(model["keyA"], model["keyB"])
        self.assertNotEqual(model["keyA"], model["keyChanged"])
        self.assertRegex(model["keyA"], r"^recovery-verify:[0-9a-f]{64}$")
        self.assertNotIn("HAPA_PRIVATE_CANARY", json.dumps(model))

    def test_namespaced_controls_truth_labels_stale_gate_and_stacked_reveal_exist(self):
        for identifier in (
            "recovery-summary", "recovery-context", "recovery-network-state",
            "recovery-resident-state", "recovery-peer-state",
            "recovery-publication-intent-state", "recovery-acknowledgement-state",
            "recovery-list", "recovery-empty", "recovery-detail",
            "recovery-conditions", "recovery-labels", "recovery-actions",
            "recovery-refresh", "recovery-verify", "recovery-materialize",
            "recovery-retry", "recovery-rebase-target", "recovery-rebase",
            "recovery-discard", "recovery-stale-gate", "recovery-stale-copy",
        ):
            self.assertIn('id="%s"' % identifier, self.html)
        recovery_code = self.js[
            self.js.index("function recoveryApi()"):
            self.js.index("function unauthorized()")
        ]
        self.assertNotIn("navigator.onLine", recovery_code)
        self.assertIn('window.matchMedia("(max-width: 1120px)").matches', recovery_code)
        self.assertIn("detail.scrollIntoView", recovery_code)
        self.assertIn('window.matchMedia("(prefers-reduced-motion: reduce)").matches', recovery_code)
        self.assertIn("selectRecoverySnapshot(buttons[index].dataset.recoveryDigest, true)", self.js)
        self.assertIn("stableKey = await recoveryApi().key(operation, command)", recovery_code)
        self.assertIn("All mutations remain disabled", recovery_code)
        self.assertNotIn('data-endpoint="/v1/sync"', self.html)
        self.assertNotIn('data-endpoint="/v1/recovery/verify"', self.html)
        self.assertIn(".hapa-button.danger", self.css)
        self.assertIn("var(--hapa-neon-red)", self.css)


if __name__ == "__main__":
    unittest.main()
