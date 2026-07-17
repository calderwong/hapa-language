import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.cli import main
from hapa_language.backup import BackupError
from hapa_language.service import HapaLanguageService
from hapa_language.storage import StorageError


ROOT = Path(__file__).resolve().parents[1]


def verified_mastery(value=0.75, strength=0.8):
    return {
        name: {
            "value": value,
            "evidence_strength": strength,
            "evidence_source": "learner_action",
            "uncertainty": round(1 - strength, 4),
            "source_stage": "novel_application",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in ("recognition", "production", "conceptual_interpretation", "confidence")
    }


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"

    def tearDown(self):
        self.temporary.cleanup()

    def invoke(self, *arguments, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        argv = ["--state-root", str(self.state_root), *arguments]
        code = main(argv, stdin=io.StringIO(stdin), stdout=stdout, stderr=stderr)
        rendered = stdout.getvalue() or stderr.getvalue()
        self.assertTrue(rendered, "CLI did not emit a JSON result")
        self.assertEqual(rendered.count("\n"), 1)
        return code, json.loads(rendered), stdout.getvalue(), stderr.getvalue()

    def private_event_count(self):
        service = HapaLanguageService(data_root=ROOT / "data", state_root=self.state_root)
        return len(service.storage.events("private"))

    def test_identity_health_and_read_commands_use_service_contract(self):
        code, about, _, _ = self.invoke("about")
        self.assertEqual(code, 0)
        self.assertEqual(about["node_id"], "hapa-language-node")
        self.assertEqual(about["contract_version"], "hapa.language.operation-result.v1")

        direct = HapaLanguageService(data_root=ROOT / "data", state_root=self.state_root)
        for command, expected in (
            (("health",), direct.health()),
            (("status",), direct.status()),
            (("readiness",), direct.readiness()),
            (("capabilities",), direct.capabilities()),
            (("cards",), direct.cards()),
            (("sources",), direct.sources()),
            (("card", "C01"), direct.card("C01")),
            (("graph", "C01"), direct.graph("C01")),
        ):
            status, result, _, _ = self.invoke(*command)
            self.assertEqual(status, 0)
            self.assertEqual(result, expected)

        status, capacity, _, _ = self.invoke("data", "capacity", "status")
        self.assertEqual(status, 0)
        self.assertEqual(
            capacity["schema"],
            "hapa.language.capacity-reservation-status.v1",
        )
        self.assertTrue(capacity["paths_redacted"])
        self.assertTrue(capacity["process_identities_redacted"])
        self.assertTrue(capacity["idempotency_keys_redacted"])

    def test_card_plane_rejected_receipt_replays_once_across_cli_invocations(self):
        code, staged, _, _ = self.invoke(
            "card-plane",
            "stage",
            "--json",
            "{}",
            "--idempotency-key",
            "cli-card-plane-stage",
        )
        self.assertEqual(code, 0)
        event = staged["export"]["cards"][0]["event"]
        receipt = {
            "schema": "hapa.card.ingress-response.v1",
            "ok": True,
            "outcome": "accepted",
            "event_id": event["event_id"],
            "card_id": event["card_id"],
            "revision": event["revision"]["resulting"],
            "origin_ack": {
                "node": "hapa-language-node",
                "sequence": event["origin"]["sequence"],
            },
            "overwind_watermark": 1,
            "ledger_position": 1,
            "receipt_id": "receipt:" + event["event_id"],
            "event_digest": event["digests"]["event"],
            "durable": False,
            "authoritative_backend": "postgres",
            "http_status": 201,
        }
        arguments = (
            "card-plane",
            "acknowledge",
            "--json",
            json.dumps({"receipt": receipt}),
            "--idempotency-key",
            "cli-card-plane-rejection",
        )
        for _attempt in range(2):
            code, error, _, _ = self.invoke(*arguments)
            self.assertEqual(code, 1)
            self.assertEqual(error["error"]["code"], "card_plane_contract_rejected")
        self.assertEqual(
            self.invoke("card-plane", "status")[1]["quarantine_count"], 1
        )
        different = dict(receipt)
        different["authoritative_backend"] = "sqlite"
        code, _error, _, _ = self.invoke(
            "card-plane",
            "acknowledge",
            "--json",
            json.dumps({"receipt": different}),
            "--idempotency-key",
            "cli-card-plane-rejection",
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            self.invoke("card-plane", "status")[1]["quarantine_count"], 1
        )

    def test_card_plane_delivery_eligibility_is_stable_read_only_json(self):
        code, result, stdout, stderr = self.invoke(
            "card-plane", "delivery-eligibility"
        )
        self.assertEqual(code, 0)
        self.assertTrue(stdout)
        self.assertFalse(stderr)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason_code"], "review_required")
        self.assertEqual(result["eligible_event_count"], 0)
        self.assertFalse(result["network_attempted"])
        self.assertFalse(result["token_loaded"])
        self.assertFalse(result["outbox_mutated"])
        self.assertFalse((self.state_root / "card-plane").exists())

    def test_usage_and_json_failures_are_single_stable_json_errors(self):
        code, error, stdout, stderr = self.invoke("card")
        self.assertEqual(code, 2)
        self.assertFalse(stdout)
        self.assertTrue(stderr)
        self.assertEqual(error["error"]["code"], "invalid_arguments")
        self.assertNotIn("Traceback", stderr)

        code, error, _, stderr = self.invoke(
            "lesson", "start", "--json", '{"card_id":"C01","card_id":"C02"}', "--dry-run"
        )
        self.assertEqual(code, 2)
        self.assertEqual(error["error"]["code"], "invalid_json")
        self.assertNotIn("Traceback", stderr)

        code, error, _, _ = self.invoke("card", "C99")
        self.assertEqual(code, 1)
        self.assertEqual(error["error"]["code"], "card_not_found")
        self.assertEqual(error["error"]["status"], 404)

    def test_lesson_practice_and_idempotent_replay(self):
        code, missing, _, _ = self.invoke("lesson", "start", "--card-id", "C01")
        self.assertEqual(code, 1)
        self.assertEqual(missing["error"]["code"], "idempotency_key_required")

        args = (
            "lesson",
            "start",
            "--card-id",
            "C01",
            "--learner-id",
            "learner:cli",
            "--idempotency-key",
            "cli.lesson.start.1",
        )
        code, started, _, _ = self.invoke(*args)
        self.assertEqual(code, 0)
        lesson_id = started["lesson"]["lesson_id"]
        self.assertFalse(started["receipt"]["idempotent"])
        code, replayed, _, _ = self.invoke(*args)
        self.assertEqual(code, 0)
        self.assertTrue(replayed["receipt"]["idempotent"])
        self.assertEqual(replayed["lesson"]["lesson_id"], lesson_id)

        code, stepped, _, _ = self.invoke(
            "lesson",
            "step",
            "--lesson-id",
            lesson_id,
            "--expected-version",
            "1",
            "--idempotency-key",
            "cli.lesson.step.1",
        )
        self.assertEqual(code, 0)
        self.assertEqual(stepped["lesson"]["version"], 2)
        current = stepped
        for index, stage_id in enumerate(started["lesson"]["sequence"][1:], start=2):
            code, current, _, _ = self.invoke(
                "lesson",
                "step",
                "--lesson-id",
                lesson_id,
                "--step",
                stage_id,
                "--expected-version",
                str(current["lesson"]["version"]),
                "--idempotency-key",
                "cli.lesson.step.%d" % index,
            )
            self.assertEqual(code, 0)
        code, completed, _, _ = self.invoke(
            "lesson",
            "complete",
            "--lesson-id",
            lesson_id,
            "--expected-version",
            str(current["lesson"]["version"]),
            "--idempotency-key",
            "cli.lesson.complete.1",
        )
        self.assertEqual(code, 0)
        self.assertEqual(completed["lesson"]["status"], "completed")

        code, practice, _, _ = self.invoke(
            "practice",
            "--json",
            json.dumps({
                "card_id": "C01",
                "learner_id": "learner:cli",
                "stage": "novel_application",
                "attempt": {
                    "cue_id": "cli.practice",
                    "response_mode": "typed",
                    "response_present": True,
                    "intervention": {"kind": "none", "applied": False},
                    "outcome": "successful",
                },
                "mastery": verified_mastery(),
            }),
            "--idempotency-key",
            "cli.practice.1",
        )
        self.assertEqual(code, 0)
        self.assertEqual(practice["practice"]["privacy_class"], "private_learner")
        code, progress, _, _ = self.invoke("progress", "--learner-id", "learner:cli")
        self.assertEqual(code, 0)
        self.assertEqual(progress["progress"]["lessons_completed"], 1)
        self.assertEqual(progress["progress"]["practice_events"], 1)
        code, reviews, _, _ = self.invoke("reviews", "--learner-id", "learner:cli")
        self.assertEqual(code, 0)
        self.assertEqual(reviews["count"], 1)

    def test_mutation_dry_run_checks_references_without_writing(self):
        code, result, _, _ = self.invoke(
            "lesson", "start", "--card-id", "C01", "--dry-run"
        )
        self.assertEqual(code, 0)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["truth_state"], "live_history_unchanged")
        self.assertEqual(result["plan"]["would_append_events"]["private"], 1)
        self.assertNotIn("command", result)
        service = HapaLanguageService(data_root=ROOT / "data", state_root=self.state_root)
        self.assertEqual(service.storage.events("private"), [])

        code, error, _, _ = self.invoke(
            "lesson", "start", "--card-id", "C99", "--dry-run"
        )
        self.assertEqual(code, 1)
        self.assertEqual(error["error"]["code"], "card_not_found")

    def test_profile_onboard_and_consent_have_cli_parity_and_dry_runs(self):
        onboarding = {
            "known_languages": ["日本語", "Italiano"],
            "goals": ["conversation", "notice_meaning_differences"],
            "privacy_acknowledged": True,
            "voice_preference": "not_now",
            "sync_preference": "ask_if_available",
        }
        code, planned, _, _ = self.invoke(
            "profile", "onboard", "--json", json.dumps(onboarding), "--dry-run"
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.private_event_count(), 0)
        self.assertTrue(planned["plan"]["onboarding_complete"])
        self.assertNotIn("known_languages", json.dumps(planned))
        self.assertNotIn("Italiano", json.dumps(planned))

        invalid_onboarding = dict(onboarding)
        invalid_onboarding["privacy_acknowledged"] = False
        for suffix in ("--dry-run", "--idempotency-key"):
            arguments = [
                "profile", "onboard", "--json", json.dumps(invalid_onboarding), suffix
            ]
            if suffix == "--idempotency-key":
                arguments.append("cli.profile.invalid-privacy")
            code, invalid, _, _ = self.invoke(*arguments)
            self.assertEqual(code, 1)
            self.assertEqual(
                invalid["error"]["code"], "privacy_acknowledgement_required"
            )
            self.assertEqual(self.private_event_count(), 0)

        code, onboarded, _, _ = self.invoke(
            "profile",
            "onboard",
            "--json",
            json.dumps(onboarding),
            "--idempotency-key",
            "cli.profile.onboard.1",
        )
        self.assertEqual(code, 0)
        self.assertTrue(onboarded["profile"]["onboarding_complete"])
        code, replayed, _, _ = self.invoke(
            "profile",
            "onboard",
            "--json",
            json.dumps(onboarding),
            "--idempotency-key",
            "cli.profile.onboard.1",
        )
        self.assertEqual(code, 0)
        self.assertTrue(replayed["receipt"]["idempotent"])
        code, profile, _, _ = self.invoke("profile")
        self.assertEqual(code, 0)
        self.assertEqual(profile["profile"]["known_languages"], onboarding["known_languages"])

        before = self.private_event_count()
        code, unavailable, _, _ = self.invoke(
            "profile",
            "consent",
            "--purpose",
            "voice_capture",
            "--allow",
            "--dry-run",
        )
        self.assertEqual(code, 1)
        self.assertEqual(unavailable["error"]["code"], "capability_unavailable")
        self.assertEqual(self.private_event_count(), before)
        code, unavailable_real, _, _ = self.invoke(
            "profile",
            "consent",
            "--purpose",
            "voice_capture",
            "--allow",
            "--idempotency-key",
            "cli.profile.unavailable-grant",
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            unavailable_real["error"]["code"], "capability_unavailable"
        )
        self.assertEqual(self.private_event_count(), before)

        code, revoke_plan, _, _ = self.invoke(
            "profile",
            "consent",
            "--purpose",
            "voice_capture",
            "--revoke",
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertFalse(revoke_plan["plan"]["allowed"])
        self.assertEqual(revoke_plan["plan"]["status"], "revoked")
        self.assertEqual(self.private_event_count(), before)
        code, revoked, _, _ = self.invoke(
            "profile",
            "consent",
            "--purpose",
            "voice_capture",
            "--revoke",
            "--idempotency-key",
            "cli.profile.consent.1",
        )
        self.assertEqual(code, 0)
        self.assertEqual(revoked["consent"]["status"], "revoked")

    def test_dry_run_matches_service_errors_for_transition_review_probes(self):
        code, started, _, _ = self.invoke(
            "lesson",
            "start",
            "--card-id",
            "C01",
            "--idempotency-key",
            "probe.lesson.start",
        )
        self.assertEqual(code, 0)
        lesson_id = started["lesson"]["lesson_id"]

        probes = [
            (
                (
                    "lesson", "step", "--lesson-id", lesson_id,
                    "--expected-version", "999",
                ),
                "stale_version",
            ),
            (
                (
                    "lesson", "step", "--lesson-id", lesson_id,
                    "--expected-version", "1", "--step", "not-the-next-step",
                ),
                "lesson_step_mismatch",
            ),
            (
                (
                    "practice", "--json",
                    '{"card_id":"C01","mastery":[]}',
                ),
                "invalid_practice",
            ),
            (
                (
                    "contributions", "propose", "--json",
                    '{"card_id":"C01","author_id":"person:author","proposal":{}}',
                ),
                "invalid_contribution",
            ),
        ]
        for number, (arguments, expected_code) in enumerate(probes):
            before = self.private_event_count()
            dry_status, dry_error, _, _ = self.invoke(*arguments, "--dry-run")
            self.assertEqual(dry_status, 1)
            self.assertEqual(dry_error["error"]["code"], expected_code)
            self.assertEqual(self.private_event_count(), before)
            real_status, real_error, _, _ = self.invoke(
                *arguments, "--idempotency-key", "probe.invalid.%d" % number
            )
            self.assertEqual(real_status, 1)
            self.assertEqual(real_error["error"]["code"], expected_code)
            self.assertEqual(self.private_event_count(), before)

        code, proposed, _, _ = self.invoke(
            "contributions",
            "propose",
            "--json",
            '{"card_id":"C01","author_id":"person:author","proposal":{"note":"review"}}',
            "--idempotency-key",
            "probe.proposal.valid",
        )
        self.assertEqual(code, 0)
        contribution_id = proposed["contribution"]["contribution_id"]
        reviewer_probe = (
            "contributions", "review", "--contribution-id", contribution_id,
            "--reviewer-id", "person:author", "--decision", "accept",
        )
        before = self.private_event_count()
        dry_status, dry_error, _, _ = self.invoke(*reviewer_probe, "--dry-run")
        self.assertEqual(dry_status, 1)
        self.assertEqual(dry_error["error"]["code"], "self_review_forbidden")
        self.assertEqual(self.private_event_count(), before)
        real_status, real_error, _, _ = self.invoke(
            *reviewer_probe, "--idempotency-key", "probe.self-review"
        )
        self.assertEqual(real_status, 1)
        self.assertEqual(real_error["error"]["code"], "self_review_forbidden")
        self.assertEqual(self.private_event_count(), before)

    def test_dry_run_plans_never_echo_private_mutation_payloads(self):
        canary = "HAPA_PRIVATE_DRY_RUN_CANARY"
        payload = {
            "card_id": "C01",
            "learner_id": "learner:private-person",
            "stage": "novel_application",
            "mastery": verified_mastery(),
            "private_evidence": {"raw_transcript": canary},
        }
        before = self.private_event_count()
        code, result, _, _ = self.invoke(
            "practice", "--json", json.dumps(payload), "--dry-run"
        )
        self.assertEqual(code, 0)
        rendered = json.dumps(result)
        self.assertNotIn(canary, rendered)
        self.assertNotIn("private_evidence", rendered)
        self.assertNotIn("learner:private-person", rendered)
        self.assertNotIn("command", result)
        self.assertEqual(result["plan"]["privacy_class"], "private_learner")
        self.assertEqual(self.private_event_count(), before)

    def test_contribution_propose_review_and_listing(self):
        code, proposed, _, _ = self.invoke(
            "contributions",
            "propose",
            "--card-id",
            "C01",
            "--author-id",
            "person:author",
            "--proposal",
            '{"note":"community review requested"}',
            "--idempotency-key",
            "cli.contribution.propose.1",
        )
        self.assertEqual(code, 0)
        contribution_id = proposed["contribution"]["contribution_id"]
        code, reviewed, _, _ = self.invoke(
            "contributions",
            "review",
            "--contribution-id",
            contribution_id,
            "--reviewer-id",
            "person:reviewer",
            "--decision",
            "accept",
            "--idempotency-key",
            "cli.contribution.review.1",
        )
        self.assertEqual(code, 0)
        self.assertEqual(reviewed["contribution"]["status"], "reviewed_candidate")
        self.assertFalse(reviewed["contribution"]["accepted_for_teaching"])
        code, listing, _, _ = self.invoke("contributions")
        self.assertEqual(code, 0)
        self.assertEqual(listing["count"], 1)

    def test_export_import_events_and_atomic_output(self):
        output = Path(self.temporary.name) / "c01.jsonld.json"
        code, written, _, _ = self.invoke(
            "export", "--card", "C01", "--output", str(output)
        )
        self.assertEqual(code, 0)
        self.assertTrue(output.is_file())
        self.assertEqual(written["status"], "exported_projection_written")

        code, verified, _, _ = self.invoke(
            "import", "--input", str(output), "--dry-run"
        )
        self.assertEqual(code, 0)
        self.assertEqual(verified["status"], "verified_not_imported")
        self.assertEqual(verified["counts"]["cards"], 1)

        code, collision, _, _ = self.invoke(
            "export", "--card", "C01", "--output", str(output)
        )
        self.assertEqual(code, 1)
        self.assertEqual(collision["error"]["code"], "output_exists")
        code, chains, _, _ = self.invoke("events", "verify")
        self.assertEqual(code, 0)
        self.assertEqual(chains["status"], "verified")

    def test_backup_create_verify_restore_dry_run_and_status(self):
        code, refused, _, _ = self.invoke(
            "backup", "create", "--idempotency-key", "backup-cli-1"
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            refused["error"]["code"], "backup_acknowledgement_required"
        )

        code, planned, _, _ = self.invoke("backup", "create", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(planned["truth_state"], "live_databases_unchanged")

        create_args = (
            "backup",
            "create",
            "--idempotency-key",
            "backup-cli-1",
            "--acknowledge-private-plaintext",
        )
        code, created, _, _ = self.invoke(*create_args)
        self.assertEqual(code, 0)
        self.assertTrue(Path(created["path"]).is_dir())
        self.assertTrue(created["contains_private_data"])
        self.assertFalse(created["receipt"]["idempotent"])
        code, replay, _, _ = self.invoke(*create_args)
        self.assertEqual(code, 0)
        self.assertEqual(replay["path"], created["path"])
        self.assertTrue(replay["receipt"]["idempotent"])

        code, status, _, _ = self.invoke("backup", "status")
        self.assertEqual(code, 0)
        self.assertTrue(status["available"])
        self.assertEqual(status["backup_count"], 1)

        code, verified, _, _ = self.invoke("backup", "verify", created["path"])
        self.assertEqual(code, 0)
        self.assertTrue(verified["ok"])
        code, restore, _, _ = self.invoke(
            "backup", "restore", created["path"], "--dry-run"
        )
        self.assertEqual(code, 0)
        self.assertEqual(restore["status"], "verified_not_restored")
        self.assertEqual(restore["truth_state"], "live_databases_unchanged")

    def test_sync_status_actions_dry_run_and_idempotency_are_truthful(self):
        code, status, _, _ = self.invoke("sync", "status")
        self.assertEqual(code, 0)
        self.assertFalse(status["acknowledged"])
        code, doctor, _, _ = self.invoke("sync", "doctor")
        self.assertEqual(code, 0)
        self.assertEqual(status["available"], doctor["available"])
        code, planned, _, _ = self.invoke(
            "sync",
            "pull",
            "--json",
            '{"host":"127.0.0.1","port":8899,"selections":[{"feed_key":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","blocks":[1]}]}',
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            planned["truth_state"], "no_feed_replica_or_custody_mutation"
        )
        self.assertFalse((self.state_root / "hypercore" / "replicas").exists())

        if status["available"]:
            command = '{"feed_id":"bundle:cli-runtime","feed_type":"bundle"}'
            code, initialized, _, _ = self.invoke(
                "sync", "init", "--json", command, "--idempotency-key", "sync-init-1"
            )
            self.assertEqual(code, 0)
            code, replay, _, _ = self.invoke(
                "sync", "init", "--json", command, "--idempotency-key", "sync-init-1"
            )
            self.assertEqual(code, 0)
            self.assertEqual(initialized["feed_key"], replay["feed_key"])
            self.assertTrue(replay["idempotent"])
            code, conflict, _, _ = self.invoke(
                "sync",
                "init",
                "--json",
                '{"feed_id":"bundle:cli-other","feed_type":"bundle"}',
                "--idempotency-key",
                "sync-init-1",
            )
            self.assertEqual(code, 1)
            self.assertEqual(conflict["error"]["code"], "idempotency_conflict")
            for action in ("inspect", "verify"):
                code, result, _, _ = self.invoke(
                    "sync", action, "--json", '{"feed_id":"bundle:cli-runtime"}'
                )
                self.assertEqual(code, 0)
                self.assertTrue(result["ok"])

    def test_doctor_init_and_smoke_are_structured(self):
        for command in (("init",), ("doctor",), ("smoke",)):
            code, result, _, _ = self.invoke(*command)
            self.assertEqual(code, 0)
            self.assertTrue(result["ok"])
        _, doctor, _, _ = self.invoke("doctor")
        self.assertIn(
            doctor["checks"]["peer_sync"]["status"],
            {"available", "degraded", "unavailable"},
        )
        self.assertFalse(doctor["checks"]["peer_sync"]["required_for_local_use"])
        _, smoke, _, _ = self.invoke("smoke")
        self.assertTrue(smoke["isolated_state"])
        self.assertTrue(smoke["checks"]["lesson_idempotency"]["ok"])
        self.assertTrue(smoke["checks"]["peer_sync_doctor"]["ok"])

    def test_serve_and_bootstrap_emit_nonsecret_automatic_session_status(self):
        class FakeServer:
            bind_host = "127.0.0.1"
            bind_port = 8893

            def __init__(self):
                self.served = False
                self.closed = False

            def serve_forever(self):
                self.served = True

            def server_close(self):
                self.closed = True

        for command in ("serve", "bootstrap"):
            fake = FakeServer()
            with mock.patch("hapa_language.api.create_server", return_value=fake):
                code, result, _, _ = self.invoke(command)
            self.assertEqual(code, 0)
            self.assertEqual(result["status"], "serving")
            self.assertEqual(
                result["browser_session_bootstrap"], "automatic_same_origin"
            )
            self.assertFalse(result["manual_bootstrap_required"])
            self.assertNotIn("bootstrap", result)
            self.assertTrue(fake.served)
            self.assertTrue(fake.closed)

    def test_adapter_failures_are_mapped_without_paths_or_exception_text(self):
        secret = "/Users/private-person/secret-state.sqlite3"
        cases = (
            (RuntimeError("failed at " + secret), "operation_failed", 500),
            (StorageError("storage failed at " + secret), "storage_error", 503),
            (BackupError("backup failed at " + secret), "backup_error", 409),
        )
        for exception, expected_code, expected_status in cases:
            with mock.patch("hapa_language.cli._dispatch", side_effect=exception):
                code, result, stdout, stderr = self.invoke("about")
            self.assertEqual(code, 1)
            self.assertFalse(stdout)
            self.assertTrue(stderr)
            self.assertEqual(result["error"]["code"], expected_code)
            self.assertEqual(result["error"]["status"], expected_status)
            self.assertNotIn(secret, stderr)
            self.assertNotIn("failed at", stderr)


if __name__ == "__main__":
    unittest.main()
