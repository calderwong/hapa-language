import http.client
import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hapa_language.api import create_server
from hapa_language.cli import main
from hapa_language.current_refresh_jobs import (
    NETWORK_EXACT_WIKIMEDIA,
    CurrentRefreshJobError,
    CurrentRefreshJobManager,
    JobStepResult,
)
from hapa_language.mutation_lock import CrossProcessMutationLock
from hapa_language.service import HapaLanguageService, ROUTE_INVENTORY
from hapa_language.wikidict_current_refresh import (
    CAPACITY_SCHEMA,
    _capacity_receipt_digest,
)


ROOT = Path(__file__).resolve().parents[1]


def capacity(now, *, ok=True, stale=False):
    measured = now - timedelta(minutes=10) if stale else now - timedelta(seconds=1)
    expires = measured + timedelta(seconds=300)
    value = {
        "schema": CAPACITY_SCHEMA,
        "append_only_observation": True,
        "measured_at": measured.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "expires_at": expires.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "ok": ok,
        "result": "capacity_ready_for_attempt_only" if ok else "capacity_blocked",
    }
    value["receipt_digest"] = _capacity_receipt_digest(value)
    return value


class FakeBackend:
    def __init__(self, clock, *, stale=False, done=True):
        self.clock = clock
        self.stale = stale
        self.done = done
        self.executions = []

    def preflight(self, operation):
        return capacity(self.clock(), stale=self.stale)

    def execute(self, operation, *, network_authority, checkpoint):
        self.executions.append((operation, network_authority, dict(checkpoint)))
        return JobStepResult(
            self.done,
            {"phase": operation, "basis_points": 10000 if self.done else 5000},
            {
                "status": "complete" if self.done else "partial",
                "operation": operation,
                "activation_performed": False,
            },
        )


class CrashBackend(FakeBackend):
    def execute(self, operation, *, network_authority, checkpoint):
        raise SystemExit("simulated process loss")


class BlockingBackend(FakeBackend):
    def __init__(self, clock):
        super().__init__(clock, done=False)
        self.started = threading.Event()
        self.release = threading.Event()

    def execute(self, operation, *, network_authority, checkpoint):
        self.started.set()
        self.release.wait(5)
        return super().execute(
            operation,
            network_authority=network_authority,
            checkpoint=checkpoint,
        )


class UnsafePayloadBackend(FakeBackend):
    def __init__(self, clock, secret):
        super().__init__(clock)
        self.secret = secret

    def execute(self, operation, *, network_authority, checkpoint):
        return JobStepResult(
            True,
            {"phase": self.secret, "basis_points": 10_000},
            {
                "operation": operation,
                "status": self.secret,
                "decision_id": self.secret,
                "counts": {self.secret: 1},
                "activation_performed": False,
            },
        )


class LeakyExceptionBackend(FakeBackend):
    def __init__(self, clock, secret):
        super().__init__(clock)
        self.secret = secret

    def execute(self, operation, *, network_authority, checkpoint):
        raise RuntimeError("backend exposed " + self.secret)


class CurrentRefreshJobLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.now = [datetime(2026, 7, 17, 5, 0, tzinfo=timezone.utc)]
        self.clock = lambda: self.now[0]

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def command(operation="plan"):
        return {
            "operation": operation,
            "expected_state": "absent",
            "expected_version": 0,
            "network_authority": (
                NETWORK_EXACT_WIKIMEDIA if operation == "fetch" else "none"
            ),
        }

    def test_empty_job_read_is_pure_and_public_results_are_closed(self):
        manager = CurrentRefreshJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        self.assertEqual(manager.list_jobs()["total"], 0)
        self.assertFalse(manager.root.exists())

        secret = str(self.state / "private" / "token")
        unsafe_root = self.state / "unsafe-result"
        unsafe_root.mkdir()
        unsafe = CurrentRefreshJobManager(
            unsafe_root,
            backend=UnsafePayloadBackend(self.clock, secret),
            clock=self.clock,
        )
        unsafe.submit(self.command(), "unsafe-result")
        completed = unsafe.run_once()
        self.assertEqual(completed["state"], "complete")
        self.assertEqual(completed["result"].get("operation"), "plan")
        self.assertNotIn(secret, json.dumps(completed, sort_keys=True))

        exception_root = self.state / "unsafe-error"
        exception_root.mkdir()
        leaky = CurrentRefreshJobManager(
            exception_root,
            backend=LeakyExceptionBackend(self.clock, secret),
            clock=self.clock,
        )
        leaky.submit(self.command(), "unsafe-error")
        failed = leaky.run_once()
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["error"]["code"], "worker_phase_failed")
        self.assertNotIn(secret, json.dumps(failed, sort_keys=True))

    def test_append_only_stable_id_duplicate_and_control_idempotency(self):
        manager = CurrentRefreshJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        first = manager.submit(self.command(), "operator-request-one")
        event_root = self.state / "data-foundation" / "current-refresh-jobs" / "events"
        before = sorted(path.name for path in event_root.glob("*.json"))
        replay = manager.submit(self.command(), "operator-request-one")
        self.assertEqual(first["job_id"], replay["job_id"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(before, sorted(path.name for path in event_root.glob("*.json")))
        self.assertEqual(first["state"], "queued")
        self.assertEqual(first["version"], 2)

        dry_cancel = manager.control(
            first["job_id"],
            {
                "action": "cancel",
                "expected_state": "queued",
                "expected_version": 2,
                "dry_run": True,
            },
            None,
        )
        self.assertTrue(dry_cancel["dry_run"])
        self.assertFalse(dry_cancel["state_mutated"])
        self.assertEqual(before, sorted(path.name for path in event_root.glob("*.json")))
        self.assertEqual(manager.job(first["job_id"])["state"], "queued")

        cancelled = manager.control(
            first["job_id"],
            {"action": "cancel", "expected_state": "queued", "expected_version": 2},
            "operator-cancel-one",
        )
        cancel_replay = manager.control(
            first["job_id"],
            {"action": "cancel", "expected_state": "queued", "expected_version": 2},
            "operator-cancel-one",
        )
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertTrue(cancel_replay["idempotent_replay"])
        self.assertEqual(cancel_replay["receipt_sha256"], cancelled["receipt_sha256"])

        late_submit_replay = manager.submit(self.command(), "operator-request-one")
        self.assertEqual(late_submit_replay["state"], "queued")
        self.assertEqual(late_submit_replay["version"], 2)
        self.assertEqual(late_submit_replay["receipt_sha256"], first["receipt_sha256"])
        resumed = manager.control(
            first["job_id"],
            {"action": "resume", "expected_state": "cancelled", "expected_version": 3},
            "operator-resume-one",
        )
        self.assertEqual(resumed["state"], "queued")
        late_cancel_replay = manager.control(
            first["job_id"],
            {"action": "cancel", "expected_state": "queued", "expected_version": 2},
            "operator-cancel-one",
        )
        self.assertEqual(late_cancel_replay["state"], "cancelled")
        self.assertEqual(late_cancel_replay["version"], 3)
        self.assertEqual(late_cancel_replay["receipt_sha256"], cancelled["receipt_sha256"])
        self.assertEqual(manager.job(first["job_id"])["state"], "queued")
        rendered = json.dumps(manager.job(first["job_id"]), sort_keys=True)
        ledger_bytes = b"".join(path.read_bytes() for path in event_root.glob("*.json"))
        self.assertNotIn("operator-request-one", rendered)
        self.assertNotIn(b"operator-request-one", ledger_bytes)
        self.assertNotIn(str(self.state), rendered)
        self.assertNotIn("receipt_path", rendered)

        with self.assertRaises(CurrentRefreshJobError) as conflict:
            manager.submit(self.command("verify"), "operator-request-one")
        self.assertEqual(conflict.exception.code, "idempotency_conflict")

    def test_submit_crash_after_requested_event_replays_and_remains_runnable(self):
        manager = CurrentRefreshJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        append = manager._append_locked
        calls = [0]

        def crash_after_append(*args, **kwargs):
            value = append(*args, **kwargs)
            calls[0] += 1
            if calls[0] == 1:
                raise SystemExit("simulated loss after durable request append")
            return value

        manager._append_locked = crash_after_append
        with self.assertRaises(SystemExit):
            manager.submit(self.command(), "request-crash-window")

        reopened = CurrentRefreshJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        replay = reopened.submit(self.command(), "request-crash-window")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["state"], "requested")
        self.assertEqual(replay["version"], 1)
        self.assertEqual(reopened.run_once()["state"], "complete")

    def test_worker_completion_replays_after_restart_and_ledger_tamper_fails_closed(self):
        backend = FakeBackend(self.clock)
        manager = CurrentRefreshJobManager(
            self.state, backend=backend, clock=self.clock
        )
        queued = manager.submit(self.command("verify"), "verify-one")
        complete = manager.run_once()
        self.assertEqual(complete["state"], "complete")
        self.assertEqual(complete["result"]["operation"], "verify")
        reopened = CurrentRefreshJobManager(
            self.state, backend=FakeBackend(self.clock), clock=self.clock
        )
        self.assertEqual(reopened.job(queued["job_id"]), complete)

        event = sorted(
            (self.state / "data-foundation" / "current-refresh-jobs" / "events").glob("*.json")
        )[-1]
        value = json.loads(event.read_text(encoding="utf-8"))
        value["state"] = "failed"
        event.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(CurrentRefreshJobError) as tampered:
            reopened.list_jobs()
        self.assertEqual(tampered.exception.code, "job_ledger_invalid")

    def test_crash_restart_expired_lease_recovery_is_append_only(self):
        crashing = CurrentRefreshJobManager(
            self.state,
            backend=CrashBackend(self.clock),
            clock=self.clock,
            lease_seconds=2,
        )
        queued = crashing.submit(self.command(), "crash-one")
        with self.assertRaises(SystemExit):
            crashing.run_once()
        running = crashing.job(queued["job_id"])
        self.assertEqual(running["state"], "running")
        self.assertIsNotNone(running["lease"])

        self.now[0] += timedelta(seconds=3)
        recovered_manager = CurrentRefreshJobManager(
            self.state,
            backend=FakeBackend(self.clock),
            clock=self.clock,
            lease_seconds=2,
        )
        receipt = recovered_manager.recover_expired()
        self.assertEqual(receipt["recovered_job_ids"], [queued["job_id"]])
        recovered = recovered_manager.job(queued["job_id"])
        self.assertEqual(recovered["state"], "recovered")
        self.assertIn("interrupted", [row["state"] for row in recovered["transitions"]])
        self.assertEqual(recovered_manager.run_once()["state"], "complete")

    def test_running_cancel_is_cooperative_and_persists_before_acknowledgement(self):
        backend = BlockingBackend(self.clock)
        manager = CurrentRefreshJobManager(
            self.state, backend=backend, clock=self.clock
        )
        queued = manager.submit(self.command(), "cancel-running")
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(manager.run_once()))
        worker.start()
        self.assertTrue(backend.started.wait(2))
        running = manager.job(queued["job_id"])
        cancelling = manager.control(
            queued["job_id"],
            {
                "action": "cancel",
                "expected_state": "running",
                "expected_version": running["version"],
            },
            "cancel-running-action",
        )
        self.assertEqual(cancelling["state"], "cancelling")
        backend.release.set()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(outcome[0]["state"], "cancelled")

    def test_worker_lease_conflict_and_stale_capacity_block_without_execute(self):
        backend = FakeBackend(self.clock)
        manager = CurrentRefreshJobManager(
            self.state, backend=backend, clock=self.clock
        )
        manager.submit(self.command(), "lease-one")
        manager._roots(create=True)
        with CrossProcessMutationLock(manager.worker_lock_path, timeout_seconds=0):
            with self.assertRaises(CurrentRefreshJobError) as conflict:
                manager.run_once()
        self.assertEqual(conflict.exception.code, "job_lease_conflict")

        other_state = self.state / "stale"
        other_state.mkdir()
        stale_backend = FakeBackend(self.clock, stale=True)
        stale = CurrentRefreshJobManager(
            other_state, backend=stale_backend, clock=self.clock
        )
        stale.submit(self.command("fetch"), "stale-capacity")
        blocked = stale.run_once()
        self.assertEqual(blocked["state"], "blocked")
        self.assertEqual(blocked["error"]["code"], "capacity_receipt_stale")
        self.assertEqual(stale_backend.executions, [])


class CurrentRefreshJobSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(data_root=ROOT / "data", state_root=self.state)
        self.now = lambda: datetime.now(timezone.utc)
        self.backend = BlockingBackend(self.now)
        self.manager = CurrentRefreshJobManager(self.state, backend=self.backend)
        self.service._current_refresh_job_manager = self.manager
        self.server = create_server(port=0, service=self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port

    def tearDown(self):
        self.backend.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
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

    def bootstrap(self):
        origin = "http://" + self.host
        result = self.request(
            "POST",
            "/session/bootstrap",
            headers={
                "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        cookie = result[1]["Set-Cookie"].split(";", 1)[0]
        return origin, cookie, result[2]["csrf_token"]

    def test_protected_api_browser_csrf_and_http_only_enqueues_background_work(self):
        command = {
            "operation": "plan",
            "expected_state": "absent",
            "expected_version": 0,
            "network_authority": "none",
        }
        self.assertEqual(
            self.request("POST", "/v1/data-foundation/current-refresh/jobs", command)[0],
            403,
        )
        origin, cookie, csrf = self.bootstrap()
        base = {"Origin": origin, "Cookie": cookie, "Idempotency-Key": "browser-plan"}
        self.assertEqual(
            self.request("POST", "/v1/data-foundation/current-refresh/jobs", command, base)[0],
            403,
        )
        base["X-Hapa-CSRF"] = csrf
        started = time.monotonic()
        queued = self.request(
            "POST", "/v1/data-foundation/current-refresh/jobs", command, base
        )
        elapsed = time.monotonic() - started
        self.assertEqual(queued[0], 202)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(queued[2]["state"], "queued")
        self.assertTrue(self.backend.started.wait(2))
        job_id = queued[2]["job_id"]
        detail = self.request(
            "GET",
            "/v1/data-foundation/current-refresh/jobs/" + job_id,
            headers={"Origin": origin, "Cookie": cookie},
        )
        self.assertEqual(detail[0], 200, detail)
        self.assertEqual(detail[2]["job_id"], job_id)
        self.assertNotIn(str(self.state), json.dumps(detail[2]))

    def test_bearer_dry_run_cli_identity_and_route_parity(self):
        command = {
            "operation": "verify",
            "expected_state": "absent",
            "expected_version": 0,
            "network_authority": "none",
            "dry_run": True,
        }
        api = self.request(
            "POST",
            "/v1/data-foundation/current-refresh/jobs",
            command,
            {
                "Authorization": "Bearer " + self.server.api_token,
                "Idempotency-Key": "parity-dry-run",
            },
        )
        self.assertEqual(api[0], 200)
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            [
                "--state-root",
                str(self.state),
                "data",
                "current",
                "verify",
                "--dry-run",
                "--idempotency-key",
                "parity-dry-run",
            ],
            stdin=io.StringIO(""),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        cli = json.loads(stdout.getvalue())
        self.assertEqual(cli, api[2])

        no_key_api = self.request(
            "POST",
            "/v1/data-foundation/current-refresh/jobs",
            command,
            {"Authorization": "Bearer " + self.server.api_token},
        )
        self.assertEqual(no_key_api[0], 200)
        json_stdout = io.StringIO()
        json_stderr = io.StringIO()
        json_code = main(
            [
                "--state-root",
                str(self.state),
                "data",
                "current",
                "verify",
                "--json",
                json.dumps({"dry_run": True, "network_authority": "none"}),
            ],
            stdin=io.StringIO(""),
            stdout=json_stdout,
            stderr=json_stderr,
        )
        self.assertEqual(json_code, 0, json_stderr.getvalue())
        self.assertEqual(json.loads(json_stdout.getvalue()), no_key_api[2])

        queued = self.manager.submit(
            {
                "operation": "plan",
                "expected_state": "absent",
                "expected_version": 0,
                "network_authority": "none",
            },
            "action-dry-run-fixture",
        )
        action = {
            "action": "cancel",
            "expected_state": "queued",
            "expected_version": queued["version"],
            "dry_run": True,
        }
        action_api = self.request(
            "POST",
            "/v1/data-foundation/current-refresh/jobs/%s/actions" % queued["job_id"],
            action,
            {"Authorization": "Bearer " + self.server.api_token},
        )
        self.assertEqual(action_api[0], 200, action_api)
        action_stdout = io.StringIO()
        action_stderr = io.StringIO()
        action_code = main(
            [
                "--state-root",
                str(self.state),
                "data",
                "current",
                "cancel",
                queued["job_id"],
                "--expected-state",
                "queued",
                "--expected-version",
                str(queued["version"]),
                "--dry-run",
            ],
            stdin=io.StringIO(""),
            stdout=action_stdout,
            stderr=action_stderr,
        )
        self.assertEqual(action_code, 0, action_stderr.getvalue())
        self.assertEqual(json.loads(action_stdout.getvalue()), action_api[2])
        self.assertEqual(self.manager.job(queued["job_id"])["state"], "queued")
        routes = {(method, path) for method, path, *_rest in ROUTE_INVENTORY}
        self.assertIn(
            ("POST", "/v1/data-foundation/current-refresh/jobs"), routes
        )
        self.assertIn(
            (
                "POST",
                "/v1/data-foundation/current-refresh/jobs/{job_id}/actions",
            ),
            routes,
        )


class CurrentRefreshJobUiTests(unittest.TestCase):
    def test_accessible_controls_auth_wiring_and_truth_states_are_resident(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")
        for token in (
            'id="current-refresh-job-state" data-state="unavailable" role="status" aria-live="polite"',
            'id="current-refresh-job-operation"',
            'id="current-refresh-network-authority" type="checkbox" disabled',
            'id="current-refresh-job-submit" type="button" data-endpoint="/v1/data-foundation/current-refresh/jobs" disabled',
            'id="current-refresh-job-cancel" type="button" disabled',
            'id="current-refresh-job-resume" type="button" disabled',
            'id="current-refresh-job-recover" type="button" disabled',
            'id="current-refresh-job-progress" max="10000" value="0"',
            'id="current-refresh-job-detail" role="status" aria-live="polite"',
        ):
            self.assertIn(token, html)
        for token in (
            '"X-Hapa-CSRF": state.csrf',
            '"Idempotency-Key": key',
            '"allow_exact_wikimedia_https"',
            'window.confirm(',
            'ambiguous requests are not replayed automatically',
            'currentRefreshJobActionPath(job.id)',
        ):
            self.assertIn(token, app)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)
        self.assertIn("@media (forced-colors: active)", css)
        self.assertIn(".current-refresh-job-console", css)
        self.assertIn("Activation is never performed", html)

    def test_browser_job_model_is_closed_and_rejects_overclaim(self):
        harness = r'''
const fs=require("fs"),vm=require("vm");
const source=fs.readFileSync("web/app.js","utf8");
const prefix=source.split("(function () {\n  \"use strict\";\n\n  const ROUTES")[0];
const context={console,URLSearchParams,TextEncoder,crypto:require("crypto").webcrypto};
context.globalThis=context; vm.createContext(context); vm.runInContext(prefix,context);
const job={
  ok:true,schema_version:"hapa.language.current-refresh-job.v1",
  job_id:"current-refresh-job:sha256:"+"a".repeat(64),operation:"fetch",state:"partial",version:4,
  created_at:"2026-07-17T05:00:00.000Z",updated_at:"2026-07-17T05:01:00.000Z",
  network_authority:"allow_exact_wikimedia_https",network_authorized:true,
  progress:{phase:"fetch",basis_points:5000,completed_members:12,total_members:24,current_language:"it",current_table:"page",capacity_result:"capacity_ready_for_attempt_only",capacity_expires_at:"2026-07-17T05:05:00.000Z",private_path:"/tmp/secret"},
  result:{private_path:"/tmp/secret"},error:null,lease:{expires_at:"2026-07-17T05:02:00.000Z"},
  receipt_sha256:"b".repeat(64),activation_performed:false,production_current_coverage_claimed:false,
  accepted_for_teaching:false,privacy_class:"local_private",export_class:"never"
};
const valid=context.HapaDataFoundation.currentRefreshJob(job);
const overclaim=context.HapaDataFoundation.currentRefreshJob({...job,activation_performed:true});
const list=context.HapaDataFoundation.currentRefreshJobs({ok:true,schema_version:"hapa.language.current-refresh-job-list.v1",results_redacted:true,items:[job],total:1,bounded:true,worker_model:"durable_background_lease_not_http_request"});
console.log(JSON.stringify({valid,overclaim,list}));
'''
        result = subprocess.run(
            ["node"], input=harness, text=True, capture_output=True, cwd=ROOT, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(value["valid"]["state"], "partial")
        self.assertEqual(value["valid"]["progress"]["completedMembers"], 12)
        self.assertIsNone(value["overclaim"])
        self.assertEqual(value["list"]["items"][0]["id"], value["valid"]["id"])
        self.assertNotIn("/tmp/secret", json.dumps(value))


if __name__ == "__main__":
    unittest.main()
