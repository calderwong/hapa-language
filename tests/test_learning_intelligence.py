import copy
import http.client
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.events import validate_event
from hapa_language.service import HapaLanguageService, ServiceError
from hapa_language.storage import scan_public_payload


ROOT = Path(__file__).resolve().parents[1]


class TestSigner:
    key_id = "test:learning-intelligence"

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return "test-signature:" + message.decode("ascii")

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and signature == self.sign(message)


def authority(actor_id, role, scope):
    return {
        "actor_id": actor_id,
        "role": role,
        "scopes": [scope],
        "status": "declared_not_verified",
    }


def mastery(value=0.7):
    return {
        name: {
            "value": value,
            "evidence_strength": 0.8,
            "evidence_source": "direct_observation",
            "uncertainty": 0.2,
            "source_stage": "novel_application",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in (
            "recognition",
            "production",
            "conceptual_interpretation",
            "confidence",
        )
    }


class LearningIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.state_root,
            identity_signer=TestSigner(),
        )

    def tearDown(self):
        self.temporary.cleanup()

    def consent_and_practice(self, count):
        for index in range(count):
            learner_id = "learner:aggregate:%d" % index
            self.service.learning_consent(
                {
                    "learner_id": learner_id,
                    "card_id": "C01",
                    "lesson_version": "1.0.0",
                    "allowed": True,
                    "expected_version": 0,
                    "authority": authority(
                        learner_id, "learner", "aggregate_research.consent"
                    ),
                },
                "consent-%d" % index,
            )
            self.service.practice(
                {
                    "card_id": "C01",
                    "learner_id": learner_id,
                    "stage": "novel_application",
                    "mastery": mastery(0.6 + index / 100.0),
                    "private_evidence": {
                        "raw_transcript": "HAPA_PRIVATE_CANARY_AGGREGATE_%d" % index,
                        "sensitive_attribute": "private-%d" % index,
                    },
                },
                "practice-%d" % index,
            )

    def derive(self, expected=0, key="derive-1"):
        return self.service.learning_aggregate_derive(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "expected_version": expected,
                "authority": authority(
                    "researcher:aggregate", "researcher", "aggregate_research.derive"
                ),
            },
            key,
        )

    def propose_and_review(self):
        proposed = self.service.lesson_revision_propose(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "candidate_version": "1.1.0",
                "expected_aggregate_version": 1,
                "teaching_change": {
                    "teaching_strategy_code": "contrastive.retrieval",
                    "target_stage_ids": ["production"],
                    "expected_effect_code": "improve.production",
                },
                "authority": authority(
                    "author:aggregate", "teaching_author", "lesson_revision.propose"
                ),
            },
            "revision-propose",
        )["revision"]
        reviewed = self.service.lesson_revision_review(
            {
                "proposal_id": proposed["proposal_id"],
                "decision": "accept",
                "note": "Independent review of a bounded teaching change.",
                "expected_version": 1,
                "authority": authority(
                    "reviewer:aggregate",
                    "teaching_reviewer",
                    "lesson_revision.review",
                ),
            },
            "revision-review",
        )["revision"]
        return proposed, reviewed

    def test_consent_and_minimized_aggregate_privacy_matrix(self):
        self.consent_and_practice(4)
        with self.assertRaises(ServiceError) as too_small:
            self.derive()
        self.assertEqual(too_small.exception.code, "aggregate_not_eligible")

        learner_id = "learner:aggregate:4"
        self.service.learning_consent(
            {
                "learner_id": learner_id,
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "allowed": True,
                "expected_version": 0,
                "authority": authority(
                    learner_id, "learner", "aggregate_research.consent"
                ),
            },
            "consent-4",
        )
        self.service.practice(
            {
                "card_id": "C01",
                "learner_id": learner_id,
                "stage": "novel_application",
                "mastery": mastery(),
                "private_evidence": {
                    "raw_transcript": "HAPA_PRIVATE_CANARY_AGGREGATE_4"
                },
            },
            "practice-4",
        )
        derived = self.derive()
        replay = self.derive()
        self.assertEqual(derived["aggregate"]["evidence"]["cohort_size"], 5)
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(derived["aggregate"]["truth_labels"]["linguistic_truth"], False)
        self.assertEqual(derived["aggregate"]["truth_labels"]["cultural_truth"], False)
        self.assertEqual(derived["aggregate"]["truth_labels"]["proven_better"], False)
        public_events = self.service.storage.events("public")
        rendered = json.dumps(public_events)
        self.assertNotIn("learner:aggregate", rendered)
        self.assertNotIn("HAPA_PRIVATE_CANARY", rendered)
        self.assertFalse(any(scan_public_payload(event["payload"]) for event in public_events))
        self.assertEqual(public_events[0]["privacy_class"], "aggregate_research")
        self.assertEqual(public_events[0]["export_class"], "consented_aggregate")
        self.assertEqual(public_events[0]["signature_status"], "signed_unverified")
        self.assertTrue(self.service.verify_events()["ok"])
        tampered = copy.deepcopy(public_events[0])
        tampered["payload"]["projection"]["state"]["evidence"]["dimension_means"][
            "recognition"
        ] = 0.0
        verification = validate_event(
            tampered, verifier=self.service._identity_signer, require_signature=True
        )
        self.assertFalse(verification.ok)
        self.assertIn("payload_digest_mismatch", verification.errors)

    def test_embedded_consent_cannot_bypass_separate_active_consent(self):
        with self.assertRaises(ServiceError) as denied:
            self.service.practice(
                {
                    "card_id": "C01",
                    "learner_id": "learner:spoof",
                    "stage": "novel_application",
                    "mastery": mastery(),
                    "consent": {
                        "contribution": {
                            "allowed": False,
                            "scope": [],
                            "recorded_at": None,
                            "revoked_at": None,
                        },
                        "aggregate_research": {
                            "allowed": True,
                            "scope": ["lesson-effectiveness"],
                            "recorded_at": "2026-07-15T00:00:00Z",
                            "revoked_at": None,
                        },
                    },
                },
                "spoofed-consent",
            )
        self.assertEqual(denied.exception.code, "aggregate_consent_required")

    def test_revocation_is_immediate_and_reconsent_does_not_resurrect_old_rows(self):
        self.consent_and_practice(5)
        self.derive()
        proposed, _reviewed = self.propose_and_review()
        learner_id = "learner:aggregate:0"
        self.service.learning_consent(
            {
                "learner_id": learner_id,
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "allowed": False,
                "expected_version": 1,
                "authority": authority(
                    learner_id, "learner", "aggregate_research.consent"
                ),
            },
            "consent-revoke-0",
        )
        status = self.service.learning_intelligence()
        self.assertEqual(status["aggregates"][0]["effective_status"], "recalculation_required")
        selection = self.service.learning_lesson_select(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:later",
                "authority": authority(
                    "learner:later", "learner", "lesson_revision.select"
                ),
            }
        )
        self.assertEqual(selection["selection"]["version"], "1.0.0")

        reconsent = self.service.learning_consent(
            {
                "learner_id": learner_id,
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "allowed": True,
                "expected_version": 2,
                "authority": authority(
                    learner_id, "learner", "aggregate_research.consent"
                ),
            },
            "consent-regrant-0",
        )
        self.assertEqual(reconsent["consent"]["epoch"], 3)
        with self.assertRaises(ServiceError) as old_epoch:
            self.derive(expected=1, key="derive-after-reconsent-without-fresh-practice")
        self.assertEqual(old_epoch.exception.code, "aggregate_not_eligible")
        self.service.practice(
            {
                "card_id": "C01",
                "learner_id": learner_id,
                "stage": "novel_application",
                "mastery": mastery(0.8),
                "private_evidence": {
                    "raw_transcript": "HAPA_PRIVATE_CANARY_FRESH_EPOCH"
                },
            },
            "practice-fresh-epoch-0",
        )
        refreshed = self.derive(expected=1, key="derive-after-fresh-epoch-practice")
        self.assertEqual(refreshed["aggregate"]["version"], 2)
        self.assertEqual(refreshed["aggregate"]["evidence"]["cohort_size"], 5)
        revision = self.service.storage.projection("private", proposed["proposal_id"])
        self.assertEqual(revision["state"]["status"], "evidence_invalidated")

    def test_withdrawal_invalidates_small_cohort_revision_and_rebuilds(self):
        self.consent_and_practice(5)
        self.derive()
        proposed, reviewed = self.propose_and_review()
        self.assertEqual(reviewed["status"], "reviewed_accepted")
        selected = self.service.learning_lesson_select(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:later",
                "authority": authority(
                    "learner:later", "learner", "lesson_revision.select"
                ),
            }
        )
        self.assertEqual(selected["selection"]["version"], "1.1.0")

        withdrawn = self.service.learning_aggregate_withdraw(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:aggregate:0",
                "withdrawal_state": "deleted",
                "reason_code": "privacy.delete_request",
                "expected_version": 1,
                "authority": authority(
                    "learner:aggregate:0", "learner", "aggregate_research.withdraw"
                ),
            },
            "withdraw-0",
        )
        self.assertEqual(withdrawn["aggregate"]["status"], "invalidated")
        self.assertIsNone(withdrawn["aggregate"]["evidence"])
        revision = self.service.storage.projection("private", proposed["proposal_id"])
        self.assertEqual(revision["state"]["status"], "evidence_invalidated")
        baseline = self.service.learning_lesson_select(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:later",
                "authority": authority(
                    "learner:later", "learner", "lesson_revision.select"
                ),
            }
        )
        self.assertEqual(baseline["selection"]["version"], "1.0.0")
        before = {
            partition: self.service.storage.projection_digest(partition)
            for partition in ("private", "public")
        }
        for partition in ("private", "public"):
            self.service.storage.rebuild_projections(partition)
        after = {
            partition: self.service.storage.projection_digest(partition)
            for partition in ("private", "public")
        }
        self.assertEqual(before, after)

    def test_withdrawal_recalculates_six_to_five_without_identity_leak(self):
        self.consent_and_practice(6)
        first = self.derive()["aggregate"]
        recalculated = self.service.learning_aggregate_withdraw(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:aggregate:0",
                "withdrawal_state": "withdrawn",
                "reason_code": "privacy.withdrawal",
                "expected_version": 1,
                "authority": authority(
                    "learner:aggregate:0", "learner", "aggregate_research.withdraw"
                ),
            },
            "withdraw-recalculate",
        )["aggregate"]
        self.assertEqual(recalculated["status"], "active")
        self.assertEqual(recalculated["version"], 2)
        self.assertEqual(recalculated["evidence"]["cohort_size"], 5)
        self.assertNotEqual(
            first["evidence"]["source_event_set_digest"],
            recalculated["evidence"]["source_event_set_digest"],
        )
        self.assertNotIn(
            "learner:aggregate:0", json.dumps(self.service.storage.events("public"))
        )

    def test_independent_review_baseline_and_later_learner_only(self):
        self.consent_and_practice(5)
        self.derive()
        proposed = self.service.lesson_revision_propose(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "candidate_version": "1.1.0",
                "expected_aggregate_version": 1,
                "teaching_change": {
                    "teaching_strategy_code": "contrastive.retrieval",
                    "target_stage_ids": ["production"],
                    "expected_effect_code": "improve.production",
                },
                "authority": authority(
                    "author:aggregate", "teaching_author", "lesson_revision.propose"
                ),
            },
            "revision-propose",
        )["revision"]
        with self.assertRaises(ServiceError) as self_review:
            self.service.lesson_revision_review(
                {
                    "proposal_id": proposed["proposal_id"],
                    "decision": "accept",
                    "note": "Self review is forbidden.",
                    "expected_version": 1,
                    "authority": authority(
                        "author:aggregate", "teaching_reviewer", "lesson_revision.review"
                    ),
                },
                "revision-self-review",
            )
        self.assertEqual(self_review.exception.code, "self_review_forbidden")
        reviewed = self.service.lesson_revision_review(
            {
                "proposal_id": proposed["proposal_id"],
                "decision": "accept",
                "note": "Independent scoped review.",
                "expected_version": 1,
                "authority": authority(
                    "reviewer:aggregate", "teaching_reviewer", "lesson_revision.review"
                ),
            },
            "revision-independent-review",
        )["revision"]
        self.assertNotIn("source_learner_ids", reviewed)
        source_selection = self.service.learning_lesson_select(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:aggregate:0",
                "authority": authority(
                    "learner:aggregate:0", "learner", "lesson_revision.select"
                ),
            }
        )["selection"]
        later_selection = self.service.learning_lesson_select(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:later",
                "authority": authority(
                    "learner:later", "learner", "lesson_revision.select"
                ),
            }
        )["selection"]
        self.assertEqual(source_selection["version"], "1.0.0")
        self.assertEqual(later_selection["version"], "1.1.0")
        self.assertEqual(later_selection["adaptation_label"], "adapted_from_aggregate_evidence")
        self.assertFalse(later_selection["proven_better"])

    def test_shared_dry_run_and_cli_json_parity_leave_history_unchanged(self):
        self.consent_and_practice(5)
        command = {
            "card_id": "C01",
            "lesson_version": "1.0.0",
            "expected_version": 0,
            "authority": authority(
                "researcher:aggregate", "researcher", "aggregate_research.derive"
            ),
        }
        def snapshot():
            return {
                partition: {
                    "event_digests": tuple(
                        event["digest"] for event in self.service.storage.events(partition)
                    ),
                    "projection_digest": self.service.storage.projection_digest(partition),
                }
                for partition in ("private", "public")
            }

        before = snapshot()
        direct = self.service.learning_intelligence_dry_run("derive", command)
        self.assertEqual(direct["plan"]["cohort_size"], 5)
        self.assertEqual(before, snapshot())
        direct_rendered = json.dumps(direct)
        for secret in (
            "researcher:aggregate",
            "learner:aggregate",
            "HAPA_PRIVATE_CANARY",
            '"authority"',
        ):
            self.assertNotIn(secret, direct_rendered)
        stdout, stderr = io.StringIO(), io.StringIO()
        code = cli_main(
            [
                "--state-root", str(self.state_root),
                "learning-intelligence", "derive",
                "--json", json.dumps(command),
                "--dry-run",
            ],
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        self.assertEqual(code, 0, stderr.getvalue())
        cli_result = json.loads(stdout.getvalue())
        self.assertEqual(cli_result["plan"]["cohort_size"], direct["plan"]["cohort_size"])
        self.assertEqual(cli_result["plan"]["would_append_events"], direct["plan"]["would_append_events"])
        self.assertEqual(before, snapshot())
        cli_rendered = json.dumps(cli_result)
        for secret in (
            "researcher:aggregate",
            "learner:aggregate",
            "HAPA_PRIVATE_CANARY",
            '"authority"',
        ):
            self.assertNotIn(secret, cli_rendered)

    def test_expected_version_and_same_process_concurrency_append_once(self):
        self.consent_and_practice(5)
        barrier = threading.Barrier(2)

        def concurrent_derive(key):
            barrier.wait()
            try:
                return ("ok", self.derive(expected=0, key=key))
            except ServiceError as exc:
                return (exc.code, None)

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(
                executor.map(concurrent_derive, ("concurrent-derive-a", "concurrent-derive-b"))
            )
        self.assertEqual([item[0] for item in outcomes].count("ok"), 1)
        self.assertEqual([item[0] for item in outcomes].count("stale_version"), 1)
        self.assertEqual(len(self.service.storage.events("public")), 1)
        with self.assertRaises(ServiceError) as stale:
            self.derive(expected=0, key="explicit-stale-derive")
        self.assertEqual(stale.exception.code, "stale_version")

        proposed = self.service.lesson_revision_propose(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "candidate_version": "1.1.0-concurrent",
                "expected_aggregate_version": 1,
                "teaching_change": {
                    "teaching_strategy_code": "contrastive.concurrent",
                    "target_stage_ids": ["production"],
                    "expected_effect_code": "improve.production",
                },
                "authority": authority(
                    "author:concurrent", "teaching_author", "lesson_revision.propose"
                ),
            },
            "concurrent-proposal",
        )["revision"]
        review_barrier = threading.Barrier(2)

        def concurrent_review(index):
            review_barrier.wait()
            try:
                return (
                    "ok",
                    self.service.lesson_revision_review(
                        {
                            "proposal_id": proposed["proposal_id"],
                            "decision": "accept",
                            "note": "Concurrent independent review %d." % index,
                            "expected_version": 1,
                            "authority": authority(
                                "reviewer:concurrent:%d" % index,
                                "teaching_reviewer",
                                "lesson_revision.review",
                            ),
                        },
                        "concurrent-review-%d" % index,
                    ),
                )
            except ServiceError as exc:
                return (exc.code, None)

        with ThreadPoolExecutor(max_workers=2) as executor:
            reviews = list(executor.map(concurrent_review, (1, 2)))
        self.assertEqual([item[0] for item in reviews].count("ok"), 1)
        self.assertEqual([item[0] for item in reviews].count("stale_version"), 1)
        review_events = [
            event
            for event in self.service.storage.events("private")
            if event["event_type"] == "learning.lesson_revision_reviewed"
        ]
        self.assertEqual(len(review_events), 1)

    def test_committed_cli_api_derive_revision_replay_and_conflict_parity(self):
        self.consent_and_practice(5)

        def invoke_cli(*arguments):
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch("hapa_language.cli._service", return_value=self.service):
                code = cli_main(
                    list(arguments),
                    stdin=io.StringIO(),
                    stdout=stdout,
                    stderr=stderr,
                )
            rendered = stdout.getvalue() or stderr.getvalue()
            return code, json.loads(rendered)

        derive_command = {
            "card_id": "C01",
            "lesson_version": "1.0.0",
            "expected_version": 0,
            "authority": authority(
                "researcher:parity", "researcher", "aggregate_research.derive"
            ),
        }
        cli_code, cli_derived = invoke_cli(
            "learning-intelligence",
            "derive",
            "--json",
            json.dumps(derive_command),
            "--idempotency-key",
            "parity-derive",
        )
        self.assertEqual(cli_code, 0)
        self.assertFalse(cli_derived["receipt"]["idempotent"])

        server = create_server(port=0, service=self.service)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = "127.0.0.1:%d" % server.bind_port

        def api_post(path, body, key):
            connection = http.client.HTTPConnection("127.0.0.1", server.bind_port, timeout=3)
            headers = {
                "Host": host,
                "Authorization": "Bearer " + server.api_token,
                "Content-Type": "application/json",
                "Idempotency-Key": key,
            }
            connection.request(
                "POST", path, body=json.dumps(body).encode("utf-8"), headers=headers
            )
            response = connection.getresponse()
            result = response.status, json.loads(response.read())
            connection.close()
            return result

        try:
            api_replay = api_post(
                "/v1/learning-intelligence/aggregates/derive",
                derive_command,
                "parity-derive",
            )
            self.assertEqual(api_replay[0], 200)
            self.assertTrue(api_replay[1]["receipt"]["idempotent"])
            self.assertEqual(
                api_replay[1]["receipt"]["event_id"],
                cli_derived["receipt"]["event_id"],
            )
            changed = copy.deepcopy(derive_command)
            changed["authority"] = authority(
                "researcher:changed", "researcher", "aggregate_research.derive"
            )
            conflict = api_post(
                "/v1/learning-intelligence/aggregates/derive",
                changed,
                "parity-derive",
            )
            self.assertEqual(conflict[0], 409)
            self.assertEqual(conflict[1]["error"]["code"], "idempotency_conflict")

            proposal_command = {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "candidate_version": "1.1.0-parity",
                "expected_aggregate_version": 1,
                "teaching_change": {
                    "teaching_strategy_code": "contrastive.parity",
                    "target_stage_ids": ["production"],
                    "expected_effect_code": "improve.production",
                },
                "authority": authority(
                    "author:parity", "teaching_author", "lesson_revision.propose"
                ),
            }
            cli_code, cli_proposed = invoke_cli(
                "learning-intelligence",
                "propose",
                "--json",
                json.dumps(proposal_command),
                "--idempotency-key",
                "parity-propose",
            )
            self.assertEqual(cli_code, 0)
            api_proposed = api_post(
                "/v1/learning-intelligence/lesson-revisions/propose",
                proposal_command,
                "parity-propose",
            )
            self.assertEqual(api_proposed[0], 200)
            self.assertTrue(api_proposed[1]["receipt"]["idempotent"])
            self.assertEqual(
                api_proposed[1]["revision"]["proposal_id"],
                cli_proposed["revision"]["proposal_id"],
            )
            changed_proposal = copy.deepcopy(proposal_command)
            changed_proposal["candidate_version"] = "1.1.1-parity-conflict"
            proposal_conflict = api_post(
                "/v1/learning-intelligence/lesson-revisions/propose",
                changed_proposal,
                "parity-propose",
            )
            self.assertEqual(proposal_conflict[0], 409)
            self.assertEqual(
                proposal_conflict[1]["error"]["code"], "idempotency_conflict"
            )

            review_command = {
                "proposal_id": cli_proposed["revision"]["proposal_id"],
                "decision": "accept",
                "note": "Independent parity review.",
                "expected_version": 1,
                "authority": authority(
                    "reviewer:parity", "teaching_reviewer", "lesson_revision.review"
                ),
            }
            api_reviewed = api_post(
                "/v1/learning-intelligence/lesson-revisions/review",
                review_command,
                "parity-review",
            )
            self.assertEqual(api_reviewed[0], 200)
            cli_code, cli_reviewed = invoke_cli(
                "learning-intelligence",
                "review",
                "--json",
                json.dumps(review_command),
                "--idempotency-key",
                "parity-review",
            )
            self.assertEqual(cli_code, 0)
            self.assertTrue(cli_reviewed["receipt"]["idempotent"])
            self.assertEqual(
                cli_reviewed["receipt"]["event_id"],
                api_reviewed[1]["receipt"]["event_id"],
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_api_is_protected_csrf_guarded_and_uses_same_dry_run(self):
        self.consent_and_practice(5)
        server = create_server(port=0, service=self.service)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = "127.0.0.1:%d" % server.bind_port
        origin = "http://" + host

        def request(method, path, body=None, headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.bind_port, timeout=3)
            request_headers = {"Host": host}
            request_headers.update(headers or {})
            encoded = None if body is None else json.dumps(body).encode("utf-8")
            if body is not None:
                request_headers["Content-Type"] = "application/json"
            connection.request(method, path, body=encoded, headers=request_headers)
            response = connection.getresponse()
            result = response.status, dict(response.getheaders()), json.loads(response.read())
            connection.close()
            return result

        try:
            self.assertEqual(request("GET", "/v1/learning-intelligence")[0], 401)
            bearer = {"Authorization": "Bearer " + server.api_token}
            self.assertEqual(
                request("GET", "/v1/learning-intelligence", headers=bearer)[0], 200
            )
            dry_command = {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "expected_version": 0,
                "dry_run": True,
                "authority": authority(
                    "researcher:aggregate", "researcher", "aggregate_research.derive"
                ),
            }
            dry = request(
                "POST",
                "/v1/learning-intelligence/aggregates/derive",
                dry_command,
                bearer,
            )
            self.assertEqual(dry[0], 200)
            self.assertEqual(dry[2]["plan"]["cohort_size"], 5)
            unsafe_authority = copy.deepcopy(dry_command)
            unsafe_authority["authority"] = {
                "actor_id": "HAPA_PRIVATE_CANARY_AUTHORITY_ACTOR",
                "role": "researcher",
                "scopes": ["wrong.scope"],
                "status": "declared_not_verified",
            }
            denied_authority = request(
                "POST",
                "/v1/learning-intelligence/aggregates/derive",
                unsafe_authority,
                bearer,
            )
            self.assertEqual(denied_authority[0], 403)
            denied_rendered = json.dumps(denied_authority[2])
            self.assertNotIn("HAPA_PRIVATE_CANARY", denied_rendered)
            self.assertNotIn("wrong.scope", denied_rendered)
            exchanged = request(
                "POST",
                "/session/bootstrap",
                None,
                {
                    "Origin": origin,
                    "Sec-Fetch-Site": "same-origin",
                    "X-Hapa-Bootstrap": "first-party-ui-v1",
                },
            )
            self.assertEqual(exchanged[2]["session_state"], "created")
            cookie = exchanged[1]["Set-Cookie"].split(";", 1)[0]
            denied = request(
                "POST",
                "/v1/learning-intelligence/aggregates/derive",
                dry_command,
                {"Cookie": cookie, "Origin": origin},
            )
            self.assertEqual(denied[0], 403)
            self.assertEqual(denied[2]["error"]["code"], "csrf_required")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
