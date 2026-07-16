import copy
import http.client
import io
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.domain.governance import (
    append_review_action,
    project_review_case,
)
from hapa_language.mutation_lock import CrossProcessMutationLock
from hapa_language.service import HapaLanguageService, ServiceError
from hapa_language.storage import Storage


ROOT = Path(__file__).resolve().parents[1]


class _LearningSigner:
    key_id = "test:governance-learning-evidence"

    def identity(self):
        return {"key_id": self.key_id}

    def sign(self, message):
        return "test-signature:" + message.decode("ascii")

    def verify(self, message, signature, *, key_id=None):
        return key_id == self.key_id and signature == self.sign(message)


def _learning_authority(actor_id, role, scope):
    return {
        "actor_id": actor_id,
        "role": role,
        "scopes": [scope],
        "status": "declared_not_verified",
    }


def _learning_mastery(value):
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


def _locked_service_mutation(state_root, queue):
    try:
        storage = Storage(state_root, busy_timeout_ms=80)
        service = HapaLanguageService(data_root=ROOT / "data", storage=storage)
        service._mutate(
            "test.cross_process_mutation",
            "governance.lock.integration",
            "test:cross-process-mutation",
            "test_object",
            {"status": "candidate"},
        )
        queue.put("unexpected_success")
    except ServiceError as exc:
        queue.put(exc.code)
    except Exception as exc:  # pragma: no cover - returned for a useful assertion
        queue.put(type(exc).__name__ + ":" + str(exc))


def _locked_governance_dry_run(state_root, queue):
    try:
        storage = Storage(state_root, busy_timeout_ms=80)
        service = HapaLanguageService(data_root=ROOT / "data", storage=storage)
        claim = service._claims["C01"]["claims"][0]
        service.governance_dry_run(
            "open",
            {
                "target_kind": "claim",
                "target_id": claim["identity"]["global_id"],
                "target_version": claim["identity"]["version"],
                "opened_by": "actor:dry-run-steward",
            },
        )
        queue.put("unexpected_success")
    except ServiceError as exc:
        queue.put(exc.code)
    except Exception as exc:  # pragma: no cover - returned for a useful assertion
        queue.put(type(exc).__name__ + ":" + str(exc))


def _actor(actor_id, role, scope, review_domain="linguistic_cultural"):
    return {
        "actor_id": actor_id,
        "declared_roles": [role],
        "declared_authority": {
            "status": "declared_not_verified",
            "review_domain": review_domain,
            "scope": copy.deepcopy(scope),
        },
        "conflict_disclosures": [],
    }


def _attestation(scope, previous_action_id, evidence_id, *, actor_id="actor:reviewer", review_domain="linguistic_cultural"):
    return {
        "action": "attest",
        "actor": _actor(
            actor_id,
            "community_reviewer",
            scope,
            review_domain=review_domain,
        ),
        "scope": copy.deepcopy(scope),
        "facet": "community_attested",
        "reason": "Scoped evidence review.",
        "evidence_ids": [evidence_id],
        "needed_evidence": [],
        "dissent": {"statement": None, "competing_claim_ids": []},
        "resolves_action_ids": [],
        "previous_action_id": previous_action_id,
        "extensions": {},
    }


def _deprecation(
    scope,
    previous_action_id,
    evidence_id,
    *,
    actor_id="actor:teaching-reviewer",
    review_domain="pedagogical_effectiveness"
):
    return {
        "action": "deprecate",
        "actor": _actor(actor_id, "teaching_reviewer", scope, review_domain),
        "scope": copy.deepcopy(scope),
        "facet": "deprecated",
        "reason": "Scoped pedagogical evidence no longer supports serving.",
        "evidence_ids": [evidence_id],
        "needed_evidence": [],
        "dissent": {"statement": None, "competing_claim_ids": []},
        "resolves_action_ids": [],
        "previous_action_id": previous_action_id,
        "extensions": {},
    }


class GovernanceServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )
        self.claim = self.service._claims["C01"]["claims"][0]

    def tearDown(self):
        self.temporary.cleanup()

    def open_case(self, key="governance.service.open"):
        return self.service.governance_review_case_open(
            {
                "target_kind": "claim",
                "target_id": self.claim["identity"]["global_id"],
                "target_version": self.claim["identity"]["version"],
                "opened_by": "actor:case-steward",
            },
            key,
        )

    def test_compact_eighty_action_storage_is_linear_and_prefix_replay_is_exact(self):
        opened = self.open_case()
        review_case_id = opened["review_case"]["review_case_id"]
        scope = self.claim["scope"]
        source_id = self.claim["evidence"][0]
        previous = None
        version = 1
        commands = []
        for index in range(80):
            key = "governance.linear.%03d" % index
            command = {
                "review_case_id": review_case_id,
                "expected_version": version,
                "action": _attestation(
                    scope,
                    previous,
                    source_id,
                    actor_id="actor:community-reviewer-%03d" % index,
                ),
            }
            commands.append((key, copy.deepcopy(command)))
            result = self.service.governance_review_action_append(command, key)
            previous = result["resume"]["previous_action_id"]
            version = result["resume"]["expected_version"]

        events = [
            event
            for event in self.service.storage.events("private")
            if event.get("aggregate_id") == review_case_id
        ]
        self.assertEqual(len(events), 81)
        action_states = [
            event["payload"]["projection"]["state"] for event in events[1:]
        ]
        self.assertEqual(sum("last_action" in state for state in action_states), 80)
        self.assertTrue(all("review_case" not in state for state in action_states))
        self.assertTrue(all("actions" not in state for state in action_states))
        self.assertTrue(
            all(
                state["last_action"]["sequence"] == index
                for index, state in enumerate(action_states, start=1)
            )
        )
        encoded_sizes = [
            len(
                json.dumps(
                    state,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
            )
            for state in action_states
        ]
        first_half = sum(encoded_sizes[:40])
        second_half = sum(encoded_sizes[40:])
        self.assertLess(second_half / first_half, 1.15)

        first = self.service._governance_case_at_version(review_case_id)
        second = self.service._governance_case_at_version(review_case_id)
        self.assertEqual(first, second)
        self.assertEqual(len(first[0]["actions"]), 80)

        replay_key, replay_command = commands[9]
        replay = self.service.governance_review_action_append(
            replay_command, replay_key
        )
        self.assertTrue(replay["receipt"]["idempotent"])
        self.assertEqual(replay["resume"]["expected_version"], 11)
        self.assertEqual(len(replay["review_case"]["actions"]), 10)
        current = self.service.governance_review_cases()["review_cases"][0]
        self.assertEqual(len(current["review_case"]["actions"]), 80)

    def test_rebuild_orders_by_aggregate_version_when_wall_clock_reverses(self):
        with mock.patch(
            "hapa_language.events.utc_now", return_value="2030-01-01T00:00:00Z"
        ):
            opened = self.open_case()
        review_case_id = opened["review_case"]["review_case_id"]
        with mock.patch(
            "hapa_language.events.utc_now", return_value="2020-01-01T00:00:00Z"
        ):
            appended = self.service.governance_review_action_append(
                {
                    "review_case_id": review_case_id,
                    "expected_version": 1,
                    "action": _attestation(
                        self.claim["scope"], None, self.claim["evidence"][0]
                    ),
                },
                "governance.clock-reversal.action",
            )
        wall_clock_order = [
            event["aggregate_version"]
            for event in self.service.storage.events("private")
            if event["aggregate_id"] == review_case_id
        ]
        self.assertEqual(wall_clock_order, [2, 1])
        listing = self.service.governance_review_cases()["review_cases"][0]
        self.assertEqual(listing["review_case"], appended["review_case"])
        self.assertEqual(listing["resume"]["expected_version"], 2)

        ordered = self.service._governance_event_groups()[review_case_id]
        duplicate = copy.deepcopy(ordered)
        duplicate[1]["aggregate_version"] = 1
        with self.assertRaises(ServiceError) as invalid_duplicate:
            self.service._governance_rebuild_events(review_case_id, duplicate)
        self.assertEqual(
            invalid_duplicate.exception.code, "governance_history_invalid"
        )
        gap = copy.deepcopy(ordered)
        gap[1]["aggregate_version"] = 3
        with self.assertRaises(ServiceError) as invalid_gap:
            self.service._governance_rebuild_events(review_case_id, gap)
        self.assertEqual(invalid_gap.exception.code, "governance_history_invalid")

    def test_review_domain_registry_never_accepts_private_learner_events(self):
        opened = self.open_case()
        review_case_id = opened["review_case"]["review_case_id"]
        private = self.service._mutate(
            "test.private_learner_canary",
            "governance.private.canary",
            "practice:PRIVATE-CANARY",
            "practice",
            {
                "learner_id": "learner:PRIVATE-CANARY",
                "private_evidence": "PRIVATE-CANARY",
            },
        )
        private_reference = "evidence:" + private["receipt"]["event_id"]
        command = {
            "review_case_id": review_case_id,
            "expected_version": 1,
            "action": _attestation(
                self.claim["scope"], None, private_reference
            ),
        }
        with self.assertRaises(ServiceError) as missing:
            self.service.governance_review_action_append(
                command, "governance.private.evidence"
            )
        self.assertEqual(missing.exception.code, "evidence_not_registered")
        self.assertNotIn("PRIVATE-CANARY", missing.exception.message)

        source_command = copy.deepcopy(command)
        source_command["action"] = _attestation(
            self.claim["scope"],
            None,
            self.claim["evidence"][0],
            review_domain="pedagogical_effectiveness",
        )
        with self.assertRaises(ServiceError) as mismatch:
            self.service.governance_review_action_append(
                source_command, "governance.domain.mismatch"
            )
        self.assertEqual(
            mismatch.exception.code, "review_domain_action_mismatch"
        )

        bypassed = append_review_action(
            opened["review_case"],
            source_command["action"],
            idempotency_key="governance.domain.persisted-bypass",
            occurred_at="2026-07-15T12:00:00Z",
        )
        bypassed_projection = project_review_case(bypassed["review_case"])
        self.service._mutate(
            "governance.review_action_appended",
            "governance.domain.persisted-bypass",
            review_case_id,
            "review_case",
            self.service._governance_action_state(
                bypassed["action"], bypassed_projection
            ),
            actor_id=bypassed["action"]["actor"]["actor_id"],
            idempotency_payload=source_command,
            expected_object_version=1,
        )
        with self.assertRaises(ServiceError) as stored_mismatch:
            self.service.governance_review_cases()
        self.assertEqual(
            stored_mismatch.exception.code, "governance_history_invalid"
        )

    def test_only_latest_current_public_aggregate_is_pedagogical_evidence(self):
        self.service._identity_signer = _LearningSigner()
        for index in range(5):
            learner_id = "learner:governance-aggregate:%d" % index
            self.service.learning_consent(
                {
                    "learner_id": learner_id,
                    "card_id": "C01",
                    "lesson_version": "1.0.0",
                    "allowed": True,
                    "expected_version": 0,
                    "authority": _learning_authority(
                        learner_id, "learner", "aggregate_research.consent"
                    ),
                },
                "governance.aggregate.consent.%d" % index,
            )
            self.service.practice(
                {
                    "card_id": "C01",
                    "learner_id": learner_id,
                    "stage": "novel_application",
                    "mastery": _learning_mastery(0.6 + index / 100.0),
                    "private_evidence": {
                        "raw_transcript": "GOVERNANCE_PRIVATE_CANARY_%d" % index
                    },
                },
                "governance.aggregate.practice.%d" % index,
            )
        opened = self.open_case()
        review_case_id = opened["review_case"]["review_case_id"]
        derive_command = {
            "card_id": "C01",
            "lesson_version": "1.0.0",
            "expected_version": 0,
            "authority": _learning_authority(
                "researcher:governance",
                "researcher",
                "aggregate_research.derive",
            ),
        }
        first = self.service.learning_aggregate_derive(
            derive_command,
            "governance.public.aggregate.v1",
        )
        second_command = copy.deepcopy(derive_command)
        second_command["expected_version"] = 1
        second = self.service.learning_aggregate_derive(
            second_command,
            "governance.public.aggregate.v2",
        )
        aggregate_id = second["aggregate"]["aggregate_id"]
        first_reference = "evidence:" + first["receipt"]["event_id"]
        reference = "evidence:" + second["receipt"]["event_id"]
        aggregate_reference = "evidence:" + aggregate_id
        registry = self.service._governance_evidence_registry()
        self.assertNotIn(first_reference, registry)
        self.assertIn(reference, registry)
        self.assertIn(aggregate_reference, registry)

        mismatched = {
            "review_case_id": review_case_id,
            "expected_version": 1,
            "action": _deprecation(
                self.claim["scope"], None, reference,
                review_domain="linguistic_cultural",
            ),
        }
        with self.assertRaises(ServiceError) as linguistic:
            self.service.governance_review_action_append(
                mismatched, "governance.public.linguistic"
            )
        self.assertEqual(
            linguistic.exception.code, "evidence_review_domain_mismatch"
        )

        pedagogical = copy.deepcopy(mismatched)
        pedagogical["action"] = _deprecation(
            self.claim["scope"], None, reference
        )
        accepted = self.service.governance_review_action_append(
            pedagogical, "governance.public.pedagogical"
        )
        self.assertEqual(accepted["action"]["evidence_ids"], [reference])

        invalidated = self.service.learning_aggregate_withdraw(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "learner_id": "learner:governance-aggregate:0",
                "withdrawal_state": "deleted",
                "reason_code": "privacy.delete_request",
                "expected_version": 2,
                "authority": _learning_authority(
                    "learner:governance-aggregate:0",
                    "learner",
                    "aggregate_research.withdraw",
                ),
            },
            "governance.public.aggregate.withdraw",
        )
        invalidation_reference = (
            "evidence:" + invalidated["aggregate_receipt"]["event_id"]
        )
        registry = self.service._governance_evidence_registry()
        self.assertNotIn(reference, registry)
        self.assertNotIn(aggregate_reference, registry)
        self.assertNotIn(invalidation_reference, registry)

    def test_contribution_handoff_is_scoped_and_cannot_promote_teaching(self):
        proposed = self.service.contribution_propose(
            {
                "card_id": "C01",
                "author_id": "actor:contributor",
                "proposal": {"text": "A scoped candidate contribution."},
                "scope": {
                    "languages": ["ja"],
                    "communities": ["review-required"],
                },
            },
            "governance.contribution.propose",
        )
        contribution = proposed["contribution"]
        opened = self.service.governance_review_case_open(
            {
                "target_kind": "contribution",
                "target_id": contribution["contribution_id"],
                "target_version": "1",
                "opened_by": "actor:contribution-steward",
            },
            "governance.contribution.open",
        )
        target = opened["review_case"]["target"]
        self.assertEqual(target["kind"], "contribution")
        self.assertEqual(
            set(target["base_scope"]),
            {
                "languages",
                "regions",
                "communities",
                "age_groups",
                "registers",
                "interaction_contexts",
                "media",
                "time",
            },
        )
        source_id = self.claim["evidence"][0]
        native_id = self.service._sources[source_id]["identity"]["native_id"]
        action = {
            "action": "accept_for_teaching",
            "actor": _actor(
                "actor:teaching-curator",
                "teaching_curator",
                target["base_scope"],
            ),
            "scope": target["base_scope"],
            "facet": "accepted_for_teaching",
            "reason": "Attempted direct contribution promotion.",
            "evidence_ids": [source_id, "license:" + native_id],
            "needed_evidence": [],
            "dissent": {"statement": None, "competing_claim_ids": []},
            "resolves_action_ids": [],
            "previous_action_id": None,
            "extensions": {},
        }
        with self.assertRaises(ServiceError) as forbidden:
            self.service.governance_review_action_append(
                {
                    "review_case_id": opened["review_case"]["review_case_id"],
                    "expected_version": 1,
                    "action": action,
                },
                "governance.contribution.promote",
            )
        self.assertEqual(
            forbidden.exception.code, "contribution_promotion_forbidden"
        )

    def test_cross_process_service_mutation_reports_bounded_lock_failure(self):
        context = multiprocessing.get_context("spawn")
        queue = context.Queue()
        lock_path = Path(self.temporary.name) / ".mutation.lock"
        with CrossProcessMutationLock(lock_path, timeout_seconds=1):
            process = context.Process(
                target=_locked_service_mutation,
                args=(self.temporary.name, queue),
            )
            process.start()
            process.join(timeout=5)
        self.assertFalse(process.is_alive())
        self.assertEqual(process.exitcode, 0)
        self.assertEqual(queue.get(timeout=1), "mutation_lock_unavailable")
        self.assertEqual(self.service.storage.events("private"), [])

        dry_run_queue = context.Queue()
        with CrossProcessMutationLock(lock_path, timeout_seconds=1):
            dry_run_process = context.Process(
                target=_locked_governance_dry_run,
                args=(self.temporary.name, dry_run_queue),
            )
            dry_run_process.start()
            dry_run_process.join(timeout=5)
        self.assertFalse(dry_run_process.is_alive())
        self.assertEqual(dry_run_process.exitcode, 0)
        self.assertEqual(
            dry_run_queue.get(timeout=1), "mutation_lock_unavailable"
        )
        self.assertEqual(self.service.storage.events("private"), [])


class GovernanceSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.origin = "http://" + self.host
        self.claim = self.server.service._claims["C01"]["claims"][0]

    def tearDown(self):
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
        result = response.status, dict(response.getheaders()), json.loads(response.read())
        connection.close()
        return result

    def invoke_cli(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch(
            "hapa_language.cli._service", return_value=self.server.service
        ):
            code = cli_main(
                list(arguments),
                stdin=io.StringIO(),
                stdout=stdout,
                stderr=stderr,
            )
        rendered = stdout.getvalue() or stderr.getvalue()
        self.assertEqual(rendered.count("\n"), 1)
        return code, json.loads(rendered)

    def test_api_cli_dry_run_auth_csrf_and_prefix_replay_share_one_contract(self):
        unauthorized = self.request("GET", "/v1/governance/review-cases")
        self.assertEqual(unauthorized[0], 401)

        bearer = {"Authorization": "Bearer " + self.server.api_token}
        routes = self.request("GET", "/v1/routes", headers=bearer)[2]["routes"]
        inventory = {(row["method"], row["path"], row["mutation"]) for row in routes}
        self.assertIn(
            ("POST", "/v1/governance/review-cases/open", True), inventory
        )
        self.assertIn(
            ("POST", "/v1/governance/curated-views/project", False), inventory
        )

        open_command = {
            "target_kind": "claim",
            "target_id": self.claim["identity"]["global_id"],
            "target_version": self.claim["identity"]["version"],
            "opened_by": "actor:surface-steward",
        }
        before = copy.deepcopy(self.server.service.storage.events("private"))
        code, planned = self.invoke_cli(
            "governance",
            "open",
            "--json",
            json.dumps(open_command),
            "--dry-run",
        )
        self.assertEqual(code, 0)
        self.assertTrue(planned["dry_run"])
        self.assertEqual(planned["plan"]["would_append_events"]["private"], 1)
        api_planned = self.request(
            "POST",
            "/v1/governance/review-cases/open",
            dict(open_command, dry_run=True),
            bearer,
        )
        self.assertEqual(api_planned[0], 200)
        self.assertEqual(
            json.dumps(api_planned[2], separators=(",", ":"), sort_keys=True),
            json.dumps(planned, separators=(",", ":"), sort_keys=True),
        )
        self.assertEqual(self.server.service.storage.events("private"), before)

        exchanged = self.request(
            "POST",
            "/session/bootstrap",
            None,
            {
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        self.assertEqual(exchanged[0], 200)
        self.assertEqual(exchanged[2]["session_state"], "created")
        cookie = exchanged[1]["Set-Cookie"].split(";", 1)[0]
        csrf = exchanged[2]["csrf_token"]
        browser_headers = {
            "Origin": self.origin,
            "Cookie": cookie,
            "Idempotency-Key": "governance.surface.open",
        }
        rejected = self.request(
            "POST",
            "/v1/governance/review-cases/open",
            open_command,
            browser_headers,
        )
        self.assertEqual(rejected[0], 403)
        browser_headers["X-Hapa-CSRF"] = csrf
        opened = self.request(
            "POST",
            "/v1/governance/review-cases/open",
            open_command,
            browser_headers,
        )
        self.assertEqual(opened[0], 200)
        review_case_id = opened[2]["review_case"]["review_case_id"]

        code, cli_replay = self.invoke_cli(
            "governance",
            "open",
            "--json",
            json.dumps(open_command),
            "--idempotency-key",
            "governance.surface.open",
        )
        self.assertEqual(code, 0)
        self.assertTrue(cli_replay["receipt"]["idempotent"])
        self.assertEqual(cli_replay["review_case"]["review_case_id"], review_case_id)

        action_command = {
            "review_case_id": review_case_id,
            "expected_version": 1,
            "action": _attestation(
                self.claim["scope"], None, self.claim["evidence"][0]
            ),
        }
        before_action_plan = copy.deepcopy(
            self.server.service.storage.events("private")
        )
        code, cli_action_plan = self.invoke_cli(
            "governance",
            "act",
            "--json",
            json.dumps(action_command),
            "--dry-run",
        )
        self.assertEqual(code, 0)
        api_action_plan = self.request(
            "POST",
            "/v1/governance/review-cases/actions",
            dict(action_command, dry_run=True),
            bearer,
        )
        self.assertEqual(api_action_plan[0], 200)
        self.assertEqual(
            json.dumps(api_action_plan[2], separators=(",", ":"), sort_keys=True),
            json.dumps(cli_action_plan, separators=(",", ":"), sort_keys=True),
        )
        self.assertEqual(
            self.server.service.storage.events("private"), before_action_plan
        )
        code, cli_action = self.invoke_cli(
            "governance",
            "act",
            "--json",
            json.dumps(action_command),
            "--idempotency-key",
            "governance.surface.action",
        )
        self.assertEqual(code, 0)
        api_replay = self.request(
            "POST",
            "/v1/governance/review-cases/actions",
            action_command,
            {
                "Authorization": "Bearer " + self.server.api_token,
                "Idempotency-Key": "governance.surface.action",
            },
        )
        self.assertEqual(api_replay[0], 200)
        self.assertTrue(api_replay[2]["receipt"]["idempotent"])
        self.assertEqual(
            api_replay[2]["action"]["action_id"],
            cli_action["action"]["action_id"],
        )
        self.assertEqual(len(api_replay[2]["review_case"]["actions"]), 1)

        listing = self.request(
            "GET",
            "/v1/governance/review-cases",
            headers={"Cookie": cookie},
        )
        self.assertEqual(listing[0], 200)
        self.assertEqual(listing[2]["count"], 1)
        self.assertEqual(
            listing[2]["review_cases"][0]["resume"]["expected_version"], 2
        )

        curator = _actor(
            "actor:surface-curator",
            "teaching_curator",
            self.claim["scope"],
        )
        view_command = {
            "card_id": "C01",
            "scope": self.claim["scope"],
            "curator": curator,
        }
        without_csrf = self.request(
            "POST",
            "/v1/governance/curated-views/project",
            view_command,
            {"Origin": self.origin, "Cookie": cookie},
        )
        self.assertEqual(without_csrf[0], 403)
        view = self.request(
            "POST",
            "/v1/governance/curated-views/project",
            view_command,
            {
                "Origin": self.origin,
                "Cookie": cookie,
                "X-Hapa-CSRF": csrf,
            },
        )
        self.assertEqual(view[0], 200)
        self.assertEqual(
            view[2]["curated_view"]["view_authority"],
            "local_curated_projection_not_consensus",
        )


if __name__ == "__main__":
    unittest.main()
