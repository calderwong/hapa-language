import copy
import http.client
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.service import HapaLanguageService, ServiceError


ROOT = Path(__file__).resolve().parents[1]
CANARY = "HAPA_PRIVATE_TRANSFER_TRAJECTORY_CANARY"


def mastery(stage):
    return {
        name: {
            "value": 0.72,
            "evidence_strength": 0.68,
            "evidence_source": "learner_action",
            "uncertainty": 0.32,
            "source_stage": stage,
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


def practice_command(learner_id, lesson, stage, *, retention="active"):
    return {
        "card_id": lesson["candidate_code"],
        "learner_id": learner_id,
        "lesson_id": lesson["lesson_id"],
        "expected_lesson_version": lesson["version"],
        "stage": stage,
        "attempt": {
            "cue_id": "trajectory.%s" % stage,
            "response_mode": "typed",
            "response_present": True,
            "intervention": {
                "kind": "contrast.frame" if stage == "intervention" else "none",
                "applied": stage == "intervention",
            },
            "outcome": "partial" if stage == "error_or_hesitation" else "successful",
        },
        "feedback": {
            "codes": ["feedback.coded"],
            "form_errors": ["form.clitic_role"] if stage == "error_or_hesitation" else [],
            "concept_errors": (
                ["concept.agent_frame_import"]
                if stage == "error_or_hesitation"
                else []
            ),
        },
        "mastery": mastery(stage),
        "private_evidence": {
            "raw_transcript": CANARY,
            "raw_audio": "private://trajectory-canary",
        },
        "retention": {
            "policy": "local_until_deleted",
            "delete_after": None,
            "withdrawal_state": retention,
        },
    }


def onboard(service, learner_id, languages=None, key="trajectory.profile"):
    return service.profile_onboard(
        {
            "learner_id": learner_id,
            "known_languages": languages or ["English"],
            "goals": ["conversation"],
            "privacy_acknowledged": True,
        },
        key,
    )


def seed_trajectory(service, learner_id="learner:trajectory-service", code="C05"):
    onboard(service, learner_id, key="trajectory.profile.%s" % code.lower())
    lessons = []
    practices = []
    for index, stage in enumerate(("error_or_hesitation", "delayed_recall")):
        lesson = service.lesson_start(
            {
                "card_id": code,
                "learner_id": learner_id,
                "lesson_id": "lesson:%s:%d" % (code.lower(), index + 1),
            },
            "trajectory.lesson.%s.%d" % (code.lower(), index + 1),
        )["lesson"]
        lessons.append(lesson)
        practices.append(
            service.practice(
                practice_command(learner_id, lesson, stage),
                "trajectory.practice.%s.%d" % (code.lower(), index + 1),
            )["practice"]
        )
    return lessons, practices


def proposal_command(practices, learner_id="learner:trajectory-service"):
    return {
        "card_id": "C05",
        "learner_id": learner_id,
        "lesson_id": None,
        "concept_domain": "participant_perspective",
        "statement_code": "possible_agent_frame_import",
        "known_language_patterns": [
            {
                "language": "English",
                "pattern_code": "agent_subject_frame",
                "relation": "possible_interference",
            }
        ],
        "learner_position": "unreviewed",
        "confidence": 0.45,
        "evidence_ids": [practices[0]["event_id"]],
        "counterevidence_ids": [],
    }


class TransferTrajectoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_cross_session_chain_replay_rebuild_and_private_custody(self):
        lessons, practices = seed_trajectory(self.service)
        command = proposal_command(practices)
        proposed = self.service.trajectory_hypothesis_propose(
            command, "trajectory.hypothesis.propose"
        )
        replay = self.service.trajectory_hypothesis_propose(
            command, "trajectory.hypothesis.propose"
        )
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(proposed["hypothesis"], replay["hypothesis"])

        revision_command = {
            "revision_of": proposed["hypothesis"]["hypothesis_id"],
            "expected_version": 1,
            "status": "revised",
            "learner_position": "confirmed",
            "confidence": 0.7,
            "counterevidence_ids": [practices[1]["event_id"]],
        }
        revised = self.service.trajectory_hypothesis_revise(
            revision_command, "trajectory.hypothesis.revise"
        )
        revised_replay = self.service.trajectory_hypothesis_revise(
            revision_command, "trajectory.hypothesis.revise"
        )
        self.assertTrue(revised_replay["receipt"]["idempotent"])
        self.assertEqual(revised["hypothesis"], revised_replay["hypothesis"])
        original_after_revision = self.service.trajectory_hypothesis_propose(
            command, "trajectory.hypothesis.propose"
        )
        self.assertTrue(original_after_revision["receipt"]["idempotent"])
        self.assertEqual(
            original_after_revision["hypothesis"]["hypothesis_id"],
            proposed["hypothesis"]["hypothesis_id"],
        )
        changed = copy.deepcopy(command)
        changed["confidence"] = 0.46
        with self.assertRaises(ServiceError) as conflict:
            self.service.trajectory_hypothesis_propose(
                changed, "trajectory.hypothesis.propose"
            )
        self.assertEqual(conflict.exception.code, "idempotency_conflict")

        projection = self.service.trajectory_project(
            {"card_id": "C05", "learner_id": "learner:trajectory-service"}
        )
        self.assertEqual(projection["trajectory"]["target_language"], "it")
        self.assertEqual(
            projection["trajectory"]["lesson_ids"],
            sorted(lesson["lesson_id"] for lesson in lessons),
        )
        self.assertEqual(
            projection["hypothesis_heads"],
            [
                {
                    "root_hypothesis_id": proposed["hypothesis"]["hypothesis_id"],
                    "head_hypothesis_id": revised["hypothesis"]["hypothesis_id"],
                    "expected_version": 2,
                }
            ],
        )
        rendered = json.dumps(projection, ensure_ascii=False)
        self.assertNotIn(CANARY, rendered)
        self.assertNotIn("private://trajectory-canary", rendered)
        self.assertEqual(self.service.storage.events("public"), [])
        chain = self.service._latest_states("transfer_hypothesis_chain")[0]
        self.assertEqual(chain["version"], 2)
        self.assertEqual(len(chain["history"]), 2)
        self.assertEqual(chain["privacy_class"], "private_learner")
        self.assertEqual(chain["export_class"], "never")

        before = copy.deepcopy(projection)
        rebuilt = self.service.storage.rebuild_projections("private")
        self.assertGreater(rebuilt.event_count, 0)
        self.assertEqual(
            before,
            self.service.trajectory_project(
                {"card_id": "C05", "learner_id": "learner:trajectory-service"}
            ),
        )

    def test_card_target_rules_and_profile_language_crosscheck(self):
        learner = "learner:target-rules"
        onboard(self.service, learner)
        lesson = self.service.lesson_start(
            {"card_id": "C02", "learner_id": learner}, "trajectory.target.lesson"
        )["lesson"]
        self.service.practice(
            practice_command(learner, lesson, "attempt"),
            "trajectory.target.practice",
        )
        with self.assertRaises(ServiceError) as required:
            self.service.trajectory_project({"card_id": "C02", "learner_id": learner})
        self.assertEqual(required.exception.code, "target_language_required")
        for target in ("en", "ko"):
            projected = self.service.trajectory_project(
                {"card_id": "C02", "learner_id": learner, "target_language": target}
            )
            self.assertEqual(projected["trajectory"]["target_language"], target)
            self.assertIsNone(projected["trajectory"]["pivot_language"])
        for target, code in (("und", "undefined_target_language"), ("it", "target_language_not_in_card")):
            with self.assertRaises(ServiceError) as invalid:
                self.service.trajectory_project(
                    {"card_id": "C02", "learner_id": learner, "target_language": target}
                )
            self.assertEqual(invalid.exception.code, code)
        with self.assertRaises(ServiceError) as mismatch:
            self.service.trajectory_project(
                {
                    "card_id": "C02",
                    "learner_id": learner,
                    "target_language": "en",
                    "known_languages": ["English", "日本語"],
                }
            )
        self.assertEqual(mismatch.exception.code, "known_language_profile_mismatch")

        c09_lesson = self.service.lesson_start(
            {"card_id": "C09", "learner_id": learner},
            "trajectory.target.c09.lesson",
        )["lesson"]
        self.service.practice(
            practice_command(learner, c09_lesson, "attempt"),
            "trajectory.target.c09.practice",
        )
        with self.assertRaises(ServiceError) as c09_required:
            self.service.trajectory_project({"card_id": "C09", "learner_id": learner})
        self.assertEqual(c09_required.exception.code, "target_language_required")
        for target in ("it", "ja"):
            self.assertEqual(
                self.service.trajectory_project(
                    {
                        "card_id": "C09",
                        "learner_id": learner,
                        "target_language": target,
                    }
                )["trajectory"]["target_language"],
                target,
            )

    def test_profile_is_required_and_labels_are_nfc_bounded(self):
        learner = "learner:unprofiled"
        lesson = self.service.lesson_start(
            {"card_id": "C05", "learner_id": learner}, "trajectory.unprofiled.lesson"
        )["lesson"]
        practice = self.service.practice(
            practice_command(learner, lesson, "attempt"),
            "trajectory.unprofiled.practice",
        )["practice"]
        with self.assertRaises(ServiceError) as missing:
            self.service.trajectory_hypothesis_propose(
                proposal_command([practice], learner), "trajectory.unprofiled.proposal"
            )
        self.assertEqual(missing.exception.code, "profile_required")

        normalized = HapaLanguageService(
            data_root=ROOT / "data", state_root=Path(self.temporary.name) / "normalized"
        )
        profile = onboard(
            normalized,
            "learner:nfc",
            languages=["Cafe\u0301"],
            key="trajectory.profile.nfc",
        )["profile"]
        self.assertEqual(profile["known_languages"], ["Caf\u00e9"])
        too_long = HapaLanguageService(
            data_root=ROOT / "data", state_root=Path(self.temporary.name) / "too-long"
        )
        with self.assertRaises(ServiceError) as invalid:
            onboard(
                too_long,
                "learner:long",
                languages=["x" * 65],
                key="trajectory.profile.long",
            )
        self.assertEqual(invalid.exception.code, "invalid_request")

    def test_retention_exclusion_and_deletion_request_semantics(self):
        learner = "learner:retention"
        onboard(self.service, learner)
        rows = {}
        for index, retention in enumerate(("active", "deletion_requested", "withdrawn")):
            lesson = self.service.lesson_start(
                {
                    "card_id": "C05",
                    "learner_id": learner,
                    "lesson_id": "lesson:retention:%d" % index,
                },
                "trajectory.retention.lesson.%d" % index,
            )["lesson"]
            rows[retention] = self.service.practice(
                practice_command(learner, lesson, "attempt", retention=retention),
                "trajectory.retention.practice.%d" % index,
            )["practice"]
        projection = self.service.trajectory_project(
            {"card_id": "C05", "learner_id": learner}
        )["trajectory"]
        projected_ids = {event["event_id"] for event in projection["events"]}
        self.assertIn(rows["active"]["event_id"], projected_ids)
        self.assertIn(rows["deletion_requested"]["event_id"], projected_ids)
        self.assertNotIn(rows["withdrawn"]["event_id"], projected_ids)
        bad = proposal_command([rows["withdrawn"]], learner)
        with self.assertRaises(ServiceError) as unavailable:
            self.service.trajectory_hypothesis_propose(
                bad, "trajectory.retention.withdrawn"
            )
        self.assertEqual(unavailable.exception.code, "trajectory_evidence_unavailable")

    def test_evidence_cannot_cross_learner_or_card_scope(self):
        _lessons, practices = seed_trajectory(self.service)
        learner = "learner:trajectory-service"

        other_card_lesson = self.service.lesson_start(
            {"card_id": "C01", "learner_id": learner},
            "trajectory.scope.other-card.lesson",
        )["lesson"]
        other_card_practice = self.service.practice(
            practice_command(learner, other_card_lesson, "attempt"),
            "trajectory.scope.other-card.practice",
        )["practice"]
        cross_card = proposal_command([other_card_practice], learner)
        with self.assertRaises(ServiceError) as card_error:
            self.service.trajectory_hypothesis_propose(
                cross_card, "trajectory.scope.other-card.proposal"
            )
        self.assertEqual(card_error.exception.code, "trajectory_evidence_unavailable")
        self.assertNotIn(CANARY, json.dumps(card_error.exception.as_dict()))

        other_learner = "learner:trajectory-other"
        onboard(
            self.service,
            other_learner,
            key="trajectory.scope.other-learner.profile",
        )
        other_lesson = self.service.lesson_start(
            {"card_id": "C05", "learner_id": other_learner},
            "trajectory.scope.other-learner.lesson",
        )["lesson"]
        other_practice = self.service.practice(
            practice_command(other_learner, other_lesson, "attempt"),
            "trajectory.scope.other-learner.practice",
        )["practice"]
        cross_learner = proposal_command([other_practice], learner)
        with self.assertRaises(ServiceError) as learner_error:
            self.service.trajectory_hypothesis_propose(
                cross_learner, "trajectory.scope.other-learner.proposal"
            )
        self.assertEqual(
            learner_error.exception.code, "trajectory_evidence_unavailable"
        )
        self.assertNotIn(CANARY, json.dumps(learner_error.exception.as_dict()))
        self.assertEqual(practices[0]["candidate_code"], "C05")

    def test_competing_revisions_cannot_fork_and_dry_run_is_isolated(self):
        _lessons, practices = seed_trajectory(self.service)
        command = proposal_command(practices)
        before_counts = {
            partition: len(self.service.storage.events(partition))
            for partition in ("private", "public")
        }
        before_digests = {
            partition: self.service.storage.projection_digest(partition)
            for partition in ("private", "public")
        }
        planned = self.service.trajectory_dry_run(
            "propose", command, "trajectory.concurrent.plan"
        )
        self.assertEqual(
            {
                partition: len(self.service.storage.events(partition))
                for partition in ("private", "public")
            },
            before_counts,
        )
        self.assertEqual(
            {
                partition: self.service.storage.projection_digest(partition)
                for partition in ("private", "public")
            },
            before_digests,
        )
        self.assertEqual(planned["plan"]["would_append_events"], {"private": 1, "public": 0})
        self.assertNotIn(CANARY, json.dumps(planned))

        proposed = self.service.trajectory_hypothesis_propose(
            command, "trajectory.concurrent.proposal"
        )

        def revise(index):
            try:
                return self.service.trajectory_hypothesis_revise(
                    {
                        "revision_of": proposed["hypothesis"]["hypothesis_id"],
                        "expected_version": 1,
                        "status": "revised",
                        "learner_position": "disputed",
                        "confidence": 0.2 + index / 10.0,
                    },
                    "trajectory.concurrent.revision.%d" % index,
                )
            except ServiceError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(revise, (1, 2)))
        successes = [item for item in outcomes if isinstance(item, dict)]
        failures = [item for item in outcomes if isinstance(item, ServiceError)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIn(failures[0].code, {"hypothesis_not_current", "stale_version"})
        chain = self.service._latest_states("transfer_hypothesis_chain")[0]
        self.assertEqual(chain["version"], 2)
        self.assertEqual(len(chain["history"]), 2)


class TransferTrajectoryAdapterTests(unittest.TestCase):
    def setUp(self):
        self.api_state = tempfile.TemporaryDirectory()
        self.cli_state = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.api_state.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        _api_lessons, self.api_practices = seed_trajectory(
            self.server.service, learner_id="learner:trajectory-adapter"
        )
        cli_service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.cli_state.name
        )
        _cli_lessons, self.cli_practices = seed_trajectory(
            cli_service, learner_id="learner:trajectory-adapter"
        )

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.api_state.cleanup()
        self.cli_state.cleanup()

    def api(self, path, body, key=None):
        headers = {"Authorization": "Bearer " + self.server.api_token}
        if key is not None:
            headers["Idempotency-Key"] = key
        status, _headers, result = self.browser_api(path, body, headers)
        return status, result

    def browser_api(self, path, body, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        request_headers = {"Host": "127.0.0.1:%d" % self.server.bind_port}
        encoded = None if body is None else json.dumps(body)
        if encoded is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        connection.request("POST", path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        result = json.loads(response.read())
        response_headers = dict(response.getheaders())
        connection.close()
        return response.status, response_headers, result

    def cli(self, action, body, *extra):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = cli_main(
            [
                "--state-root",
                self.cli_state.name,
                "trajectory",
                action,
                "--json",
                json.dumps(body),
                *extra,
            ],
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        return code, json.loads(stdout.getvalue() or stderr.getvalue())

    @staticmethod
    def without_time(value):
        result = copy.deepcopy(value)
        result.pop("recorded_at", None)
        return result

    def test_api_cli_project_mutation_dry_run_and_capability_parity(self):
        api_command = proposal_command(
            self.api_practices, "learner:trajectory-adapter"
        )
        cli_command = proposal_command(
            self.cli_practices, "learner:trajectory-adapter"
        )
        status, missing_key = self.api(
            "/v1/trajectories/hypotheses/propose", api_command
        )
        self.assertEqual(status, 400)
        self.assertEqual(missing_key["error"]["code"], "idempotency_key_required")

        dry_body = dict(api_command, dry_run=True)
        status, api_plan = self.api(
            "/v1/trajectories/hypotheses/propose",
            dry_body,
            "trajectory.adapter.plan",
        )
        code, cli_plan = self.cli(
            "propose",
            cli_command,
            "--dry-run",
            "--idempotency-key",
            "trajectory.adapter.plan",
        )
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        self.assertEqual(api_plan, cli_plan)

        status, api_proposed = self.api(
            "/v1/trajectories/hypotheses/propose",
            api_command,
            "trajectory.adapter.proposal",
        )
        code, cli_proposed = self.cli(
            "propose",
            cli_command,
            "--idempotency-key",
            "trajectory.adapter.proposal",
        )
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.without_time(api_proposed["hypothesis"]),
            self.without_time(cli_proposed["hypothesis"]),
        )
        self.assertEqual(api_proposed["chain_receipt"], cli_proposed["chain_receipt"])

        api_revision = {
            "revision_of": api_proposed["hypothesis"]["hypothesis_id"],
            "expected_version": 1,
            "status": "revised",
            "learner_position": "confirmed",
            "confidence": 0.7,
            "counterevidence_ids": [self.api_practices[1]["event_id"]],
        }
        cli_revision = {
            **api_revision,
            "counterevidence_ids": [self.cli_practices[1]["event_id"]],
        }
        status, api_revised = self.api(
            "/v1/trajectories/hypotheses/revise",
            api_revision,
            "trajectory.adapter.revision",
        )
        code, cli_revised = self.cli(
            "revise",
            cli_revision,
            "--idempotency-key",
            "trajectory.adapter.revision",
        )
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.without_time(api_revised["hypothesis"]),
            self.without_time(cli_revised["hypothesis"]),
        )
        self.assertEqual(api_revised["chain_receipt"], cli_revised["chain_receipt"])
        self.assertEqual(api_revised["chain_receipt"]["recorded_version"], 2)

        project = {
            "card_id": "C05",
            "learner_id": "learner:trajectory-adapter",
        }
        status, api_projection = self.api("/v1/trajectories/project", project)
        code, cli_projection = self.cli("project", project)
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        for field in (
            "learner_id",
            "card_id",
            "lesson_ids",
            "lesson_versions",
            "known_languages",
            "target_language",
            "pivot_language",
            "errors",
            "hypothesis_lineage",
            "truth",
            "privacy_class",
            "export_class",
        ):
            self.assertEqual(
                api_projection["trajectory"][field],
                cli_projection["trajectory"][field],
            )
        self.assertEqual(
            api_projection["hypothesis_heads"], cli_projection["hypothesis_heads"]
        )
        self.assertNotIn(CANARY, json.dumps(api_projection))
        self.assertNotIn(CANARY, json.dumps(cli_projection))

        capability = self.server.service.capabilities()["capabilities"][
            "transfer_trajectories"
        ]
        self.assertEqual(
            capability["surfaces"],
            {"api": "available", "cli": "available", "browser_ui": "unavailable"},
        )
        route_pairs = {
            (row["method"], row["path"])
            for row in self.server.service.routes()["routes"]
        }
        self.assertIn(("POST", "/v1/trajectories/project"), route_pairs)
        self.assertIn(
            ("POST", "/v1/trajectories/hypotheses/propose"), route_pairs
        )
        self.assertIn(
            ("POST", "/v1/trajectories/hypotheses/revise"), route_pairs
        )

        invalid_api = copy.deepcopy(api_command)
        invalid_api["unexpected"] = CANARY
        invalid_cli = copy.deepcopy(cli_command)
        invalid_cli["unexpected"] = CANARY
        status, api_error = self.api(
            "/v1/trajectories/hypotheses/propose",
            invalid_api,
            "trajectory.adapter.invalid",
        )
        code, cli_error = self.cli(
            "propose",
            invalid_cli,
            "--idempotency-key",
            "trajectory.adapter.invalid",
        )
        self.assertEqual(status, 400)
        self.assertEqual(code, 1)
        self.assertEqual(api_error["error"], cli_error["error"])
        self.assertNotIn(CANARY, json.dumps(api_error))
        self.assertNotIn(CANARY, json.dumps(cli_error))

    def test_trajectory_posts_require_authority_and_browser_csrf(self):
        proposal = proposal_command(
            self.api_practices, "learner:trajectory-adapter"
        )
        probes = {
            "/v1/trajectories/project": {
                "card_id": "C05",
                "learner_id": "learner:trajectory-adapter",
            },
            "/v1/trajectories/hypotheses/propose": proposal,
            "/v1/trajectories/hypotheses/revise": {
                "revision_of": "hypothesis:not-stored",
                "expected_version": 1,
                "status": "revised",
                "learner_position": "unreviewed",
                "confidence": 0.5,
            },
        }
        origin = "http://127.0.0.1:%d" % self.server.bind_port
        for path, body in probes.items():
            status, _headers, payload = self.browser_api(
                path, body, {"Origin": origin}
            )
            self.assertEqual(status, 401)
            self.assertEqual(payload["error"]["code"], "session_required")
            self.assertNotIn(CANARY, json.dumps(payload))

        status, headers, bootstrap = self.browser_api(
            "/session/bootstrap",
            None,
            {
                "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(bootstrap["session_state"], "created")
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        for path, body in probes.items():
            status, _headers, payload = self.browser_api(
                path,
                body,
                {
                    "Origin": origin,
                    "Cookie": cookie,
                    "Idempotency-Key": "trajectory.browser.csrf",
                },
            )
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"]["code"], "csrf_required")
            self.assertNotIn(CANARY, json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
