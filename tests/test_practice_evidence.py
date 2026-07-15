import copy
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.domain.learning import (
    CORE_MASTERY_DIMENSIONS,
    LEARNER_EVENT_SCHEMA,
    MASTERY_DIMENSIONS,
    TRAJECTORY_STAGE_ORDER,
)
from hapa_language.service import HapaLanguageService, ServiceError


ROOT = Path(__file__).resolve().parents[1]
CANARY = "HAPA_PRIVATE_CANARY_PRACTICE_EVIDENCE"


def mastery(*, source="learner_action", value=0.8, strength=0.8, uncertainty=0.2):
    return {
        name: {
            "value": value,
            "evidence_strength": strength,
            "evidence_source": source,
            "uncertainty": uncertainty,
            "source_stage": "novel_application",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in ("recognition", "production", "conceptual_interpretation", "confidence")
    }


def practice_command(**updates):
    command = {
        "card_id": "C01",
        "learner_id": "learner:practice-test",
        "stage": "novel_application",
        "attempt": {
            "cue_id": "lesson.final.application",
            "response_mode": "typed",
            "response_present": True,
            "intervention": {"kind": "none", "applied": False},
            "outcome": "successful",
        },
        "feedback": {
            "codes": ["feedback.coded"],
            "form_errors": ["form.word_order"],
            "concept_errors": ["concept.frame_selection"],
        },
        "mastery": mastery(),
        "private_evidence": {
            "raw_transcript": CANARY,
            "coded_stage_trace": [{"stage_id": "production", "outcome": "observed"}],
        },
        "retention": {
            "policy": "local_until_deleted",
            "delete_after": None,
            "withdrawal_state": "active",
        },
    }
    command.update(updates)
    return command


class PracticeEvidenceServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_private_attempt_is_redacted_and_credit_is_evidence_derived(self):
        result = self.service.practice(practice_command(), "practice.evidence.accepted")
        practice = result["practice"]
        rendered = json.dumps(result)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("private_evidence", practice)
        self.assertEqual(practice["credit_status"], "accepted")
        self.assertEqual(practice["credit_delta"], 6.4)
        self.assertEqual(practice["credit_receipt"]["policy"], "evidence_derived_reversible_no_vanity_rewards")
        self.assertEqual(practice["credit_receipt"]["basis"], "schema_validated_local_attestation")
        self.assertFalse(practice["credit_receipt"]["independent_verification"])
        self.assertFalse(practice["credit_receipt"]["pedagogical_proof"])
        self.assertEqual(practice["truth_state"], "private_observation_not_pedagogical_proof")
        self.assertEqual(practice["evidence_custody"], "private_learner_non_exportable")
        self.assertEqual(practice["retention_status"]["policy"], "local_until_deleted")
        self.assertFalse(practice["consent_status"]["contribution"]["allowed"])
        self.assertFalse(practice["consent_status"]["aggregate_research"]["allowed"])

        stored = self.service.storage.projection("private", practice["practice_id"])["state"]
        self.assertEqual(stored["private_evidence"]["raw_transcript"], CANARY)
        progress = self.service.progress("learner:practice-test")["progress"]
        self.assertNotIn(CANARY, json.dumps(progress))
        sheet = progress["character_sheet"]
        self.assertEqual(sheet["xp"], 6.4)
        self.assertEqual(sheet["learning_credit"]["basis"], "schema_validated_local_attestation")
        self.assertFalse(sheet["learning_credit"]["independent_verification"])
        self.assertFalse(sheet["learning_credit"]["pedagogical_proof"])
        self.assertEqual(sheet["dimensions"]["confidence"]["evidence_weighted_value"], 0.8)
        self.assertEqual(sheet["dimensions"]["conceptual_interpretation"]["mean_uncertainty"], 0.2)
        self.assertEqual(sheet["error_evidence"]["form"], {"form.word_order": 1})
        self.assertEqual(sheet["error_evidence"]["concept"], {"concept.frame_selection": 1})
        self.assertEqual(sheet["trajectory"]["observed_stages"], ["novel_application"])
        self.assertNotIn(CANARY, json.dumps(self.service.export_jsonld(["C01"])))

    def test_committed_schema_is_exact_v2_and_documents_safe_legacy_migration(self):
        schema = json.loads((ROOT / "schemas" / "learner.schema.json").read_text(encoding="utf-8"))
        expected_fields = {
            "schema_version", "event_id", "learner_id", "card_id", "lesson_id",
            "lesson_version", "stage", "observed_at", "attempt", "feedback",
            "mastery", "private_evidence", "consent", "retention",
            "privacy_class", "export_class", "extensions",
        }
        self.assertEqual(schema["properties"]["schema_version"]["const"], LEARNER_EVENT_SCHEMA)
        self.assertEqual(set(schema["required"]), expected_fields)
        self.assertEqual(set(schema["properties"]), expected_fields)
        self.assertEqual(tuple(schema["$defs"]["trajectoryStage"]["enum"]), TRAJECTORY_STAGE_ORDER)
        self.assertEqual(
            tuple(schema["$defs"]["mastery"]["required"]), CORE_MASTERY_DIMENSIONS
        )
        self.assertEqual(
            set(schema["$defs"]["mastery"]["properties"]), set(MASTERY_DIMENSIONS)
        )
        self.assertEqual(schema["x-hapa-migration"]["legacy_read"], "safe_uncredited_projection_only")
        self.assertEqual(schema["x-hapa-migration"]["legacy_rewrite"], "forbidden")

    def test_pre_v2_projection_remains_readable_but_never_earns_or_relabels(self):
        self.service._mutate(
            "practice.recorded",
            "practice.legacy.fixture",
            "practice:legacy-fixture",
            "practice",
            {
                "practice_id": "practice:legacy-fixture",
                "learner_id": "learner:practice-test",
                "candidate_code": "C01",
                "card_id": "legacy-card-c01",
                "stage": "attempt",
                "mastery": {"meaning": "emerging", "form": "unobserved"},
                "private_evidence": {"raw_transcript": CANARY},
                "recorded_at": "2026-07-14T12:00:00Z",
                "privacy_class": "private_learner",
                "export_class": "never",
            },
            actor_id="learner:practice-test",
            idempotency_payload={"legacy_fixture": True},
            expected_object_version=0,
        )
        progress = self.service.progress("learner:practice-test")["progress"]
        self.assertEqual(progress["practice_events"], 1)
        self.assertEqual(progress["legacy_uncredited_practice_events"], 1)
        self.assertEqual(progress["latest_mastery"], {})
        self.assertEqual(progress["character_sheet"]["xp"], 0.0)
        self.assertEqual(progress["character_sheet"]["legacy_migration"], "safe_uncredited_projection_only")
        self.assertNotIn(CANARY, json.dumps(progress))

    def test_self_report_and_incomplete_work_receive_explicit_zero_credit(self):
        self_report = practice_command(
            mastery=mastery(source="self_report"), private_evidence={"raw_transcript": CANARY}
        )
        result = self.service.practice(self_report, "practice.evidence.self-report")
        self.assertEqual(result["practice"]["credit_status"], "zero_credit")
        self.assertEqual(result["practice"]["credit_delta"], 0.0)
        self.assertIn("source_not_verifiable", result["practice"]["credit_receipt"]["reason_codes"])

        incomplete = practice_command(mastery={"recognition": {"value": 0.8, "evidence_strength": 0.8}})
        result = self.service.practice(incomplete, "practice.evidence.incomplete")
        self.assertEqual(result["practice"]["credit_status"], "zero_credit")
        self.assertIn("core_dimension_unobserved", result["practice"]["credit_receipt"]["reason_codes"])
        progress = self.service.progress("learner:practice-test")["progress"]
        self.assertEqual(progress["character_sheet"]["xp"], 0.0)

    def test_credit_reversal_is_exact_idempotent_and_one_time(self):
        original = self.service.practice(practice_command(), "practice.evidence.to-reverse")["practice"]
        reversal_command = {
            "action": "reverse_credit",
            "reversal_of": original["practice_id"],
            "learner_id": "learner:practice-test",
            "reason_code": "learner.withdrawal",
            "expected_credit_version": original["version"],
        }
        first = self.service.practice(reversal_command, "practice.evidence.reverse")
        replay = self.service.practice(reversal_command, "practice.evidence.reverse")
        self.assertEqual(first["practice"]["credit_delta"], -original["credit_delta"])
        self.assertEqual(first["practice"]["credit_status"], "reversed")
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(self.service.progress("learner:practice-test")["progress"]["character_sheet"]["xp"], 0.0)
        with self.assertRaisesRegex(ServiceError, "already reversed"):
            self.service.practice(
                {**reversal_command, "reason_code": "evidence.corrected"},
                "practice.evidence.reverse-again",
            )

    def test_unknown_fields_ranges_and_raw_values_fail_without_echo(self):
        probes = []
        top = practice_command()
        top["unexpected"] = CANARY
        probes.append(top)
        nested = practice_command()
        nested["attempt"] = {**nested["attempt"], "raw_response": CANARY}
        probes.append(nested)
        raw_cue = practice_command()
        raw_cue["attempt"] = {**raw_cue["attempt"], "cue_id": CANARY}
        probes.append(raw_cue)
        bad_mastery = practice_command()
        bad_mastery["mastery"]["recognition"]["value"] = 1.1
        probes.append(bad_mastery)
        missing_source_stage = practice_command()
        missing_source_stage["mastery"]["recognition"]["source_stage"] = None
        probes.append(missing_source_stage)
        bad_feedback = practice_command()
        bad_feedback["feedback"]["form_errors"] = [{"raw": CANARY}]
        probes.append(bad_feedback)
        bad_consent = practice_command(
            consent={
                "contribution": {
                    "allowed": True,
                    "scope": ["contribution"],
                    "recorded_at": None,
                    "revoked_at": None,
                },
                "aggregate_research": {
                    "allowed": False,
                    "scope": [],
                    "recorded_at": None,
                    "revoked_at": None,
                },
            }
        )
        probes.append(bad_consent)
        false_retention = practice_command(
            retention={
                "policy": "session_only",
                "delete_after": None,
                "withdrawal_state": "active",
            }
        )
        probes.append(false_retention)
        for number, command in enumerate(probes):
            with self.assertRaises(ServiceError) as caught:
                self.service.practice(command, "practice.evidence.invalid.%d" % number)
            self.assertNotIn(CANARY, json.dumps(caught.exception.as_dict()))
        self.assertEqual(self.service.storage.events("private"), [])

    def test_lesson_card_learner_and_optimistic_references_are_validated(self):
        lesson = self.service.lesson_start(
            {"card_id": "C01", "learner_id": "learner:practice-test"},
            "practice.lesson.start",
        )["lesson"]
        linked = practice_command(
            lesson_id=lesson["lesson_id"], expected_lesson_version=lesson["version"]
        )
        self.assertEqual(
            self.service.practice(linked, "practice.lesson.linked")["practice"]["lesson_id"],
            lesson["lesson_id"],
        )
        with self.assertRaisesRegex(ServiceError, "references do not match"):
            self.service.practice(
                {**linked, "card_id": "C02"}, "practice.lesson.card-mismatch"
            )
        with self.assertRaisesRegex(ServiceError, "references do not match"):
            self.service.practice(
                {**linked, "learner_id": "learner:someone-else"},
                "practice.lesson.learner-mismatch",
            )
        with self.assertRaisesRegex(ServiceError, "stored version has changed"):
            self.service.practice(
                {**linked, "expected_lesson_version": lesson["version"] + 1},
                "practice.lesson.stale",
            )

    def test_record_idempotency_conflict_is_safe(self):
        command = practice_command()
        first = self.service.practice(command, "practice.evidence.idempotent")
        replay = self.service.practice(command, "practice.evidence.idempotent")
        self.assertEqual(first["practice"]["practice_id"], replay["practice"]["practice_id"])
        self.assertTrue(replay["receipt"]["idempotent"])
        changed = copy.deepcopy(command)
        changed["mastery"]["recognition"]["value"] = 0.7
        with self.assertRaisesRegex(ServiceError, "different request"):
            self.service.practice(changed, "practice.evidence.idempotent")


class PracticeEvidenceAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api_state = tempfile.TemporaryDirectory()
        self.cli_state = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.api_state.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.api_state.cleanup()
        self.cli_state.cleanup()

    def api_request(self, command, key):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=3)
        headers = {
            "Host": "127.0.0.1:%d" % self.server.bind_port,
            "Authorization": "Bearer " + self.server.api_token,
            "Content-Type": "application/json",
            "Idempotency-Key": key,
        }
        connection.request("POST", "/v1/practice", body=json.dumps(command), headers=headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        return response.status, payload

    def cli(self, command, *extra):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = cli_main(
            [
                "--state-root", self.cli_state.name, "practice", "--json",
                json.dumps(command), *extra,
            ],
            stdin=io.StringIO(), stdout=stdout, stderr=stderr,
        )
        return code, json.loads(stdout.getvalue() or stderr.getvalue())

    def test_api_and_json_cli_share_redacted_receipts_and_cli_dry_run(self):
        command = practice_command()
        status, api = self.api_request(command, "practice.adapter.parity")
        code, cli = self.cli(command, "--idempotency-key", "practice.adapter.parity")
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        for field in (
            "record_type", "practice_id", "candidate_code", "card_id", "stage",
            "mastery", "feedback", "credit_event", "credit_receipt", "credit_status",
            "credit_delta", "privacy_class", "export_class", "evidence_custody",
        ):
            self.assertEqual(api["practice"][field], cli["practice"][field])
        self.assertNotIn(CANARY, json.dumps(api))
        self.assertNotIn(CANARY, json.dumps(cli))

        fresh = practice_command(learner_id="learner:dry-run")
        before = HapaLanguageService(data_root=ROOT / "data", state_root=self.cli_state.name).storage.events("private")
        code, planned = self.cli(fresh, "--dry-run")
        after = HapaLanguageService(data_root=ROOT / "data", state_root=self.cli_state.name).storage.events("private")
        self.assertEqual(code, 0)
        self.assertEqual(before, after)
        self.assertEqual(planned["plan"]["credit_status"], "accepted")
        self.assertEqual(planned["plan"]["credit_delta"], 6.4)
        self.assertNotIn(CANARY, json.dumps(planned))

    def test_adapter_error_does_not_echo_raw_unknown_value(self):
        command = practice_command(unexpected=CANARY)
        status, api = self.api_request(command, "practice.adapter.invalid")
        code, cli = self.cli(command, "--idempotency-key", "practice.adapter.invalid")
        self.assertEqual(status, 400)
        self.assertEqual(code, 1)
        self.assertEqual(api["error"]["code"], cli["error"]["code"])
        self.assertNotIn(CANARY, json.dumps(api))
        self.assertNotIn(CANARY, json.dumps(cli))


if __name__ == "__main__":
    unittest.main()
